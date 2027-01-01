"""Regression tests for the standalone event/HP layer, using synthetic DSL skills."""
from functools import partial
import unittest

from src.engine.combat import Actor, Battle
from src.skills.dsl.book import SkillBook
from src.skills.dsl.effects import (apply, bind_link, buff, cleanse, ground_hot, heal, hot,
                                   max_hp_fraction, previous_heal_fraction, status,
                                   periodic_damage as damage_status)
from src.skills.dsl.model import Direction, EventKind, HealingModifier, Linked, Target
from src.skills.dsl.triggers import on, status_trigger


BOOK = SkillBook("test")
CURE = BOOK.spell("Cure", heal(100))
PARTY = BOOK.ability("Party", heal(100, Target.PARTY))


CLEANSE = BOOK.ability("Cleanse", cleanse())


def periodic_damage(battle, actor, amount, duration, dispellable=False):
    # Test a periodic state directly, with exactly the same apply/expiry path as HoT.
    rule = on(status_trigger(EventKind.TICK),
              lambda ctx: ctx.battle.resolve_hp(((ctx.holder, -amount, amount),),
                                               damage_type="dot", name="DoT"))
    battle.apply(status("DoT", duration/1000, rules=(rule,), dispellable=dispellable, periodic="damage"), actor)


class BattleTests(unittest.TestCase):
    def make_party(self, **kwargs):
        a = Actor("a", "test", 1000, 2, .8, .5, 1.5, .9)
        b = Actor("b", "test", 1000, 1)
        return Battle([a, b], **kwargs)

    def test_countdown_and_equal_time_order(self):
        battle = self.make_party(start=-5000, tick_phase=0)
        a, b = battle.actors
        battle.schedule(-2000, battle.cast, a, CURE, b)
        battle.schedule(-5000, battle.prepare_damage, b, 400)
        battle.schedule(0, battle.prepare_damage, b, 100)
        battle.schedule(0, battle.cast, a, CURE, b)
        battle.run(0)
        self.assertEqual(b.hp, 900)
        self.assertEqual([t for t, e in battle.events if e.kind is EventKind.HEAL_RESOLVED],
                         [-2000, 0])
        with self.assertRaises(ValueError):
            battle.schedule(-1000, battle.prepare_damage, b, 1)

    def test_damage_snapshot_and_dot(self):
        battle = self.make_party(tick_phase=1000)
        a, _ = battle.actors
        battle.schedule(0, partial(battle.prepare_damage, a, 200, delay=2000,
                                   statuses=(damage_status(60, 5000, "DoT"),)))
        battle.run(0)
        a.magic_defense = 1
        battle.run(7000)
        # Impact 100, tick at 4s (30); expires before the 7s tick.
        self.assertEqual(a.hp, 870)
        damage = [(t,e.amount,e.raw_amount) for t,e in battle.events
                  if e.kind is EventKind.DAMAGE_RECEIVED]
        self.assertEqual(damage, [(2000,100,200), (4000,30,60)])

    def test_delayed_damage_without_status_uses_prepared_value(self):
        battle = self.make_party(tick_phase=1000)
        a, _ = battle.actors
        battle.prepare_damage(a, 200, delay=2000)
        self.assertEqual(a.hp, 1000)
        a.magic_defense = 1
        battle.run(2000)
        self.assertEqual(a.hp, 900)
        t, event = battle.events[-1]
        self.assertEqual((t, event.kind, event.amount, event.raw_amount, event.reduced_pct),
                         (2000, EventKind.DAMAGE_RECEIVED, 100, 200, .5))

    def test_dot_refresh_expiry_and_cleanse(self):
        battle = self.make_party(tick_phase=0)
        a, _ = battle.actors
        battle.schedule(0, periodic_damage, battle, a, 30, 3000, True)
        battle.schedule(2000, periodic_damage, battle, a, 50, 6000, True)
        battle.run(3000)
        self.assertEqual(a.hp, 920)
        battle.cast(a, CLEANSE, a)
        self.assertFalse(a.statuses)
        battle.cast(a, CLEANSE, a)
        battle.run(9000)
        self.assertEqual(a.hp, 920)
        self.assertFalse(a.statuses)

    def test_expiry_before_tick(self):
        battle = self.make_party(tick_phase=0)
        a, _ = battle.actors
        battle.schedule(0, periodic_damage, battle, a, 20, 3000)
        battle.run(3000)
        self.assertEqual(a.hp, 980)
        self.assertFalse(a.statuses)

    def test_equal_time_queued_impact_vs_immediate(self):
        battle = self.make_party(tick_phase=1)
        a, b = battle.actors
        battle.schedule(0, partial(battle.prepare_damage, b, 400, delay=0))
        battle.schedule(0, battle.cast, a, CURE, b)
        battle.run(0)
        # Explicit zero delay still prepares and queues impact after existing actions.
        self.assertEqual(b.hp, 600)
        battle.prepare_damage(b, 100)
        self.assertEqual(b.hp, 500)

    def test_regen_independent_and_split_runs(self):
        def scenario():
            battle = self.make_party(start=-4000, seed=42, natural_regen=True)
            battle.schedule(-4000, battle.prepare_damage, None, 400)
            return battle
        whole = scenario()
        split = scenario()
        whole.run(15000)
        split.run(0).run(3000).run(3000).run(15000)
        self.assertEqual(whole.tick_phase, split.tick_phase)
        phases = lambda b: [(a.id, phase, amount) for a, phase, amount in b.regen_ticks]
        self.assertEqual(phases(whole), phases(split))
        self.assertEqual(len({phase for _, phase, _ in whole.regen_ticks}), 2)
        for actor, phase, amount in whole.regen_ticks:
            self.assertEqual(amount, 10)
            ticks = [t for t,e in whole.events if e.name == "naturalHeal" and e.target is actor]
            self.assertTrue(ticks)
            self.assertTrue(all(t % 3000 == phase for t in ticks))
        self.assertEqual([a.hp for a in whole.actors], [a.hp for a in split.actors])
        trace = lambda b: [(t,e.kind,e.target.id,e.hp_after) for t,e in b.events]
        self.assertEqual(trace(whole), trace(split))

    def test_raw_healing_pet_fixed_and_critical(self):
        battle = self.make_party()
        a, b = battle.actors
        skill = BOOK.ability("Pet", heal(100), heal(previous_heal_fraction(.5)),
                             heal(max_hp_fraction(.1)), pet=True)
        battle.prepare_damage(b, 600)
        battle.cast(a, skill, b, {"critical": True})
        heals = [e.amount for _,e in battle.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(heals, [270,135,100])
        self.assertEqual(b.hp, 905)
        battle.cast(a, CURE, b)
        event = [e for _,e in battle.events if e.kind is EventKind.HEAL_RESOLVED][-1]
        self.assertEqual((event.amount,event.effective,event.hp_after), (200,95,1000))

    def test_critical_seed_does_not_change_phases(self):
        plain = self.make_party(seed=123, natural_regen=True)
        def scenario():
            battle = self.make_party(seed=123, natural_regen=True, crit_rate=.5)
            a, b = battle.actors
            for _ in range(12):
                battle.cast(a, CURE, b)
            return battle
        first, second = scenario(), scenario()
        self.assertEqual(plain.tick_phase, first.tick_phase)
        self.assertEqual([phase for _, phase, _ in plain.regen_ticks],
                         [phase for _, phase, _ in first.regen_ticks])
        amounts = lambda b: [e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(amounts(first), amounts(second))
        self.assertEqual(set(amounts(first)), {200,300})

    def test_signed_hp_resolution_and_event_magnitudes(self):
        battle = self.make_party()
        a, b = battle.actors
        battle.resolve_hp(((a, -250.9, 500),), damage_type="magic", name="Hit")
        battle.resolve_hp(((a, 400, None),), source=b, name="Recovery")
        battle.resolve_hp(((a, 0, None),), source=b)
        battle.resolve_hp(((b, 0, 0),), damage_type="magic")
        battle.resolve_hp(((a, -2000, 2000),), damage_type="physical")
        battle.resolve_hp(((a, 1000, None),), source=b)
        self.assertEqual((a.hp,b.hp), (0,1000))
        events = [e for _,e in battle.events]
        self.assertEqual([(e.kind,e.amount,e.effective,e.hp_before,e.hp_after) for e in events],
                         [(EventKind.DAMAGE_RECEIVED,250,250,1000,750),
                          (EventKind.HEAL_RESOLVED,400,250,750,1000),
                          (EventKind.DAMAGE_RECEIVED,0,0,1000,1000),
                          (EventKind.DAMAGE_RECEIVED,2000,1000,1000,0)])
        self.assertAlmostEqual(events[0].reduced_pct, .5018)
        self.assertFalse(events[2].hit)

    def test_party_atomic_damage_and_no_raise(self):
        snapshots = []
        battle = self.make_party(observer=lambda b,e: snapshots.append(
            tuple(a.hp for a in b.actors)), observe_kinds={EventKind.DAMAGE_RECEIVED})
        a, b = battle.actors
        battle.schedule(0, periodic_damage, battle, b, 50, 12000)
        battle.schedule(0, battle.prepare_damage, None, 1200)
        battle.schedule(1000, battle.cast, a, PARTY)
        battle.run(12000)
        self.assertEqual(snapshots, [(400,0),(400,0)])
        self.assertEqual(b.hp, 0)
        self.assertEqual(a.hp, 600)
        self.assertFalse(b.statuses)

    def test_link_and_hit_events(self):
        battle = self.make_party()
        a, b = battle.actors
        battle.prepare_damage(b, 400)
        battle.cast(a, BOOK.ability("Link", bind_link("partner")), b)
        self.assertIs(a.links["partner"], b)
        battle.cast(a, BOOK.ability("Linked heal", heal(100, Linked("partner"))))
        attack = BOOK.ability("Attack", tags=("attack",))
        battle.cast(a, attack, params={"hits": 3})
        battle.cast(a, attack, params={"hits": 0})
        self.assertEqual(b.hp, 800)
        self.assertEqual(sum(e.kind is EventKind.ACTION_HIT for _,e in battle.events), 3)

    def test_logging_does_not_change_state(self):
        kinds = {EventKind.DAMAGE_RECEIVED, EventKind.HEAL_RESOLVED}
        def scenario(**kwargs):
            battle = self.make_party(start=-3000, seed=42, natural_regen=True, **kwargs)
            a, b = battle.actors
            battle.schedule(-3000, battle.prepare_damage, None, 700)
            battle.schedule(0, battle.cast, a, PARTY)
            battle.schedule(1000, periodic_damage, battle, b, 40, 7000)
            return battle.run(10000)
        observed = []
        full = scenario()
        preview = scenario(record_events=False, observe_kinds=kinds,
                           observer=lambda b,e: observed.append((b.now,e.hp_after)))
        self.assertEqual(preview.events, [])
        self.assertEqual(observed, [(t,e.hp_after) for t,e in full.events if e.kind in kinds])
        self.assertNotIn(EventKind.HP_CHANGED, [e.kind for _,e in full.events])
        self.assertEqual([a.hp for a in full.actors], [a.hp for a in preview.actors])

    def test_refresh_on_expiry_and_tick(self):
        battle = self.make_party(tick_phase=0)
        a, _ = battle.actors
        battle.schedule(0, periodic_damage, battle, a, 20, 3000)
        battle.schedule(3000, periodic_damage, battle, a, 40, 3000)
        battle.run(6000)
        self.assertEqual(a.hp, 940)
        trace = [(t,e.kind) for t,e in battle.events]
        self.assertLess(trace.index((3000, EventKind.EXPIRE)), trace.index((3000, EventKind.APPLY)))
        self.assertLess(trace.index((3000, EventKind.APPLY)), trace.index((3000, EventKind.DAMAGE_RECEIVED)))


    def test_hot_snapshot_and_ground_live_share_tick(self):
        battle = self.make_party(tick_phase=1000)
        a, b = battle.actors
        # Heal amounts, not effective HP, are compared to avoid overheal artifacts.
        amp = BOOK.ability("Amp", buff("amp", 2, HealingModifier(Direction.OUTGOING, 1.5)))
        regen = BOOK.ability("Regen", hot("regen", 100, 8))
        ground = BOOK.ability("Ground", ground_hot("field", 100, 8,
                                                   HealingModifier(Direction.INCOMING, 1.1)))
        battle.cast(a, amp)
        battle.cast(a, regen, b)
        battle.cast(a, ground)
        battle.run(7000)
        amounts = lambda name: [(t,e.amount) for t,e in battle.events
                                if e.kind is EventKind.HEAL_RESOLVED and e.name == name and e.target is b]
        self.assertEqual(amounts("regen"), [(1000,300),(4000,300),(7000,300)])
        # Source amp expires at 2s; field's incoming aura is refreshed on its own ticks.
        self.assertEqual(amounts("field"), [(1000,330),(4000,220),(7000,220)])
        initial = [e.amount for t,e in battle.events
                   if t == 0 and e.kind is EventKind.HEAL_RESOLVED and e.target is b]
        self.assertEqual(initial, [300])  # Initial pulse does not receive its own aura.

    def test_hot_and_dot_share_registry_and_cleanse_is_generic(self):
        battle = self.make_party(tick_phase=0, crit_rate=1)
        a, b = battle.actors
        # A dispellable ordinary nonperiodic status must also be eligible for cleanse.
        battle.apply(status("debuff", 9, dispellable=True), b)
        battle.cast(a, BOOK.ability("Regen", hot("regen", 20, 6)), b)
        periodic_damage(battle, b, 100, 6000, True)
        self.assertEqual(len(b.statuses), 3)
        self.assertEqual({inst.spec.id: inst.spec.periodic for inst in b.statuses.values()},
                         {"debuff": None, "regen": "heal", "DoT": "damage"})
        self.assertEqual(len(battle.subscriptions[EventKind.TICK]), 2)
        battle.cast(a, CLEANSE, b)
        self.assertEqual({inst.spec.id for inst in b.statuses.values()}, {"regen", "DoT"})
        battle.run(0)
        battle.cast(a, CLEANSE, b)
        battle.run(6000)
        self.assertFalse(b.statuses)
        self.assertFalse(battle.subscriptions[EventKind.TICK])
        self.assertEqual([t for t,e in battle.events if e.name == "regen"
                          and e.kind is EventKind.HEAL_RESOLVED], [0,3000])

    def test_refresh_is_source_specific_and_expiry_is_instance_specific(self):
        battle = self.make_party(tick_phase=0)
        a, b = battle.actors
        regen = BOOK.ability("Regen", hot("regen", 10, 6))
        battle.cast(a, regen, b)
        battle.cast(b, regen, b)
        battle.run(0)
        battle.schedule(2000, battle.cast, a, regen, b)
        battle.run(6000)
        self.assertEqual(len(b.statuses), 1)
        self.assertIs(next(iter(b.statuses.values())).source, a)
        battle.run(8000)
        self.assertFalse(b.statuses)
        self.assertFalse(battle.subscriptions[EventKind.TICK])


    def test_random_crit_is_rolled_each_tick(self):
        battle = self.make_party(seed=123, tick_phase=0, crit_rate=.5)
        a, b = battle.actors
        battle.cast(a, BOOK.ability("Regen", hot("regen", 100, 36000/1000)), b)
        battle.run(36000)
        amounts = [e.amount for _,e in battle.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(len(amounts), 12)
        self.assertEqual(set(amounts), {200,300})

    def test_generic_expiry_rule_and_tick_gates(self):
        battle = self.make_party(tick_phase=0)
        a, b = battle.actors
        rules = (on(status_trigger(EventKind.TICK), heal(10), cooldown=6, consume=1),
                 on(status_trigger(EventKind.EXPIRE), heal(30)))
        skill = BOOK.ability("Status", apply(status("state", 9, stacks=2, rules=rules)))
        battle.cast(a, skill, b)
        battle.run(9000)
        heals = [(t,e.amount) for t,e in battle.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(heals, [(0,20),(6000,20),(9000,60)])
        self.assertFalse(b.statuses)


if __name__ == "__main__":
    unittest.main()
