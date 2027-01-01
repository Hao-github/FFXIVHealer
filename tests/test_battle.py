"""Regression tests for the standalone event/HP layer, using synthetic DSL skills."""
from functools import partial
import unittest

from src.engine.combat import Actor, Battle
from src.skills.dsl.book import SkillBook
from src.skills.dsl.effects import bind_link, heal, max_hp_fraction, previous_heal_fraction
from src.skills.dsl.model import EventKind, Linked, Target


BOOK = SkillBook("test")
CURE = BOOK.spell("Cure", heal(100))
PARTY = BOOK.ability("Party", heal(100, Target.PARTY))


class BattleTests(unittest.TestCase):
    def make_party(self, **kwargs):
        a = Actor("a", "test", 1000, 2, .8, .5, 1.5, .9)
        b = Actor("b", "test", 1000, 1)
        return Battle([a, b], **kwargs)

    def test_countdown_and_equal_time_order(self):
        battle = self.make_party(start=-5000, tick_phase=0)
        a, b = battle.actors
        battle.schedule(-2000, battle.cast, a, CURE, b)
        battle.schedule(-5000, battle.damage, b, 400)
        battle.schedule(0, battle.damage, b, 100)
        battle.schedule(0, battle.cast, a, CURE, b)
        battle.run(0)
        self.assertEqual(b.hp, 900)
        self.assertEqual([t for t, e in battle.events if e.kind is EventKind.HEAL_RESOLVED],
                         [-2000, 0])
        with self.assertRaises(ValueError):
            battle.schedule(-1000, battle.damage, b, 1)

    def test_damage_snapshot_and_dot(self):
        battle = self.make_party(tick_phase=1000)
        a, _ = battle.actors
        battle.schedule(0, partial(battle.damage, a, 200, delay=2000,
                                   dot=(60, 5000, "DoT", False)))
        battle.run(0)
        a.magic_defense = 1
        battle.run(7000)
        # Impact 100, tick at 4s (30); expires before the 7s tick.
        self.assertEqual(a.hp, 870)
        damage = [(t,e.amount,e.raw_amount) for t,e in battle.events
                  if e.kind is EventKind.DAMAGE_RECEIVED]
        self.assertEqual(damage, [(2000,100,200), (4000,30,60)])

    def test_dot_refresh_expiry_and_cleanse(self):
        battle = self.make_party(tick_phase=0)
        a, _ = battle.actors
        battle.schedule(0, battle.apply_dot, a, 30, 3000, "DoT", True)
        battle.schedule(2000, battle.apply_dot, a, 50, 6000, "DoT", True)
        battle.run(3000)
        self.assertEqual(a.hp, 920)
        self.assertTrue(battle.cleanse(a))
        self.assertFalse(battle.cleanse(a))
        battle.run(9000)
        self.assertEqual(a.hp, 920)
        self.assertFalse(battle.dots)

    def test_expiry_before_tick(self):
        battle = self.make_party(tick_phase=0)
        a, _ = battle.actors
        battle.schedule(0, battle.apply_dot, a, 20, 3000)
        battle.run(3000)
        self.assertEqual(a.hp, 980)
        self.assertFalse(battle.dots)

    def test_equal_time_queued_impact_vs_immediate(self):
        battle = self.make_party(tick_phase=1)
        a, b = battle.actors
        battle.schedule(0, partial(battle.damage, b, 400, delay=0))
        battle.schedule(0, battle.cast, a, CURE, b)
        battle.run(0)
        # Explicit zero delay still prepares and queues impact after existing actions.
        self.assertEqual(b.hp, 600)
        battle.damage(b, 100)
        self.assertEqual(b.hp, 500)

    def test_regen_independent_and_split_runs(self):
        def scenario():
            battle = self.make_party(start=-4000, seed=42, natural_regen=True)
            battle.schedule(-4000, battle.damage, None, 400)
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
        battle.damage(b, 600)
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

    def test_party_atomic_damage_and_no_raise(self):
        snapshots = []
        battle = self.make_party(observer=lambda b,e: snapshots.append(
            tuple(a.hp for a in b.actors)), observe_kinds={EventKind.DAMAGE_RECEIVED})
        a, b = battle.actors
        battle.schedule(0, battle.apply_dot, b, 50, 12000)
        battle.schedule(0, battle.damage, None, 1200)
        battle.schedule(1000, battle.cast, a, PARTY)
        battle.run(12000)
        self.assertEqual(snapshots, [(400,0),(400,0)])
        self.assertEqual(b.hp, 0)
        self.assertEqual(a.hp, 600)
        self.assertFalse(battle.dots)

    def test_link_and_hit_events(self):
        battle = self.make_party()
        a, b = battle.actors
        battle.damage(b, 400)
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
            battle.schedule(-3000, battle.damage, None, 700)
            battle.schedule(0, battle.cast, a, PARTY)
            battle.schedule(1000, battle.apply_dot, b, 40, 7000)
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
        battle.schedule(0, battle.apply_dot, a, 20, 3000)
        battle.schedule(3000, battle.apply_dot, a, 40, 3000)
        battle.run(6000)
        self.assertEqual(a.hp, 940)
        trace = [(t,e.kind) for t,e in battle.events]
        self.assertLess(trace.index((3000, EventKind.EXPIRE)), trace.index((3000, EventKind.APPLY)))
        self.assertLess(trace.index((3000, EventKind.APPLY)), trace.index((3000, EventKind.DAMAGE_RECEIVED)))


if __name__ == "__main__":
    unittest.main()
