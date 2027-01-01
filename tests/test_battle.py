"""Regression tests for the standalone event/HP layer, using synthetic DSL skills."""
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
        battle = self.make_party(tick_phase=0)
        battle.schedule_action(-2, "a", CURE, "b")
        battle.schedule_damage(-5, "b", 400)
        battle.schedule_damage(0, "b", 100)
        battle.schedule_action(0, "a", CURE, "b")
        battle.run()
        self.assertEqual(battle.actors["b"].hp, 900)
        self.assertEqual([t for t, e in battle.events if e.kind is EventKind.HEAL_RESOLVED],
                         [-2000, 0])
        with self.assertRaises(ValueError):
            battle.schedule_damage(-1, "b", 1)

    def test_damage_snapshot_and_dot_horizon(self):
        battle = self.make_party(tick_phase=1)
        battle.schedule_raid_damage(0, 2, "a", 200, dot={"value": 60, "duration": 5})
        battle.run(0)
        battle.actors["a"].magic_defense = 1
        battle.run()
        # Impact 100, ticks at 4s (30); expires before the 7s tick.
        self.assertEqual(battle.now, 7000)
        self.assertEqual(battle.actors["a"].hp, 870)
        damage = [(t,e.amount,e.raw_amount) for t,e in battle.events
                  if e.kind is EventKind.DAMAGE_RECEIVED]
        self.assertEqual(damage, [(2000,100,200), (4000,30,60)])

    def test_dot_refresh_expiry_and_cleanse(self):
        battle = self.make_party(tick_phase=0)
        battle.schedule_dot(0, "a", 30, 3, dispellable=True)
        battle.schedule_dot(2, "a", 50, 6, dispellable=True)
        battle.run(3)
        self.assertEqual(battle.actors["a"].hp, 920)
        self.assertTrue(battle.cleanse(battle.actors["a"]))
        self.assertFalse(battle.cleanse(battle.actors["a"]))
        battle.run(9)
        self.assertEqual(battle.actors["a"].hp, 920)
        self.assertFalse(battle.dots)

    def test_expiry_before_tick(self):
        battle = self.make_party(tick_phase=0)
        battle.schedule_dot(0, "a", 20, 3)
        battle.run()
        self.assertEqual(battle.actors["a"].hp, 980)
        self.assertFalse(battle.dots)

    def test_regen_independent_and_split_runs(self):
        def scenario():
            battle = self.make_party(seed=42, natural_regen=True)
            battle.schedule_damage(-4, None, 400)
            return battle
        whole = scenario()
        split = scenario()
        whole.run(15)
        split.run(0).run(3).run(15)
        self.assertEqual(whole.tick_phase, split.tick_phase)
        self.assertEqual(whole.regen_phases, split.regen_phases)
        self.assertEqual(len(set(whole.regen_phases.values())), 2)
        for actor, phase in whole.regen_phases.items():
            ticks = [t for t,e in whole.events if e.name == "naturalHeal" and e.target.id == actor]
            self.assertTrue(ticks)
            self.assertTrue(all(t % 3000 == phase for t in ticks))
            self.assertEqual(whole.actors[actor].hp, split.actors[actor].hp)
        trace = lambda b: [(t,e.kind,e.target.id,e.hp_after) for t,e in b.events]
        self.assertEqual(trace(whole), trace(split))

    def test_raw_healing_pet_fixed_and_critical(self):
        battle = self.make_party()
        skill = BOOK.ability("Pet", heal(100), heal(previous_heal_fraction(.5)),
                             heal(max_hp_fraction(.1)), pet=True)
        battle.damage("b", 600)
        battle.cast("a", skill, "b", {"critical": True})
        heals = [e.amount for _,e in battle.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(heals, [270,135,100])
        self.assertEqual(battle.actors["b"].hp, 905)
        battle.cast("a", CURE, "b")
        event = [e for _,e in battle.events if e.kind is EventKind.HEAL_RESOLVED][-1]
        self.assertEqual((event.amount,event.effective,event.hp_after), (200,95,1000))

    def test_critical_seed_does_not_change_phases(self):
        plain = self.make_party(seed=123, natural_regen=True)
        def scenario():
            battle = self.make_party(seed=123, natural_regen=True, crit_rate=.5)
            for _ in range(12):
                battle.cast("a", CURE, "b")
            return battle
        first, second = scenario(), scenario()
        self.assertEqual(plain.tick_phase, first.tick_phase)
        self.assertEqual(plain.regen_phases, first.regen_phases)
        amounts = lambda b: [e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED]
        self.assertEqual(amounts(first), amounts(second))
        self.assertEqual(set(amounts(first)), {200,300})

    def test_party_atomic_damage_and_no_raise(self):
        snapshots = []
        battle = self.make_party(observer=lambda b,e: snapshots.append(
            tuple(a.hp for a in b.actors.values())), observe_kinds={EventKind.DAMAGE_RECEIVED})
        battle.schedule_dot(0, "b", 50, 12)
        battle.schedule_damage(0, None, 1200)
        battle.schedule_action(1, "a", PARTY)
        battle.run()
        self.assertEqual(snapshots, [(400,0),(400,0)])
        self.assertEqual(battle.actors["b"].hp, 0)
        self.assertEqual(battle.actors["a"].hp, 600)
        self.assertFalse(battle.dots)

    def test_link_and_hit_events(self):
        battle = self.make_party()
        battle.damage("b", 400)
        battle.cast("a", BOOK.ability("Link", bind_link("partner")), "b")
        battle.cast("a", BOOK.ability("Linked heal", heal(100, Linked("partner"))))
        attack = BOOK.ability("Attack", tags=("attack",))
        battle.cast("a", attack, params={"hits": 3})
        battle.cast("a", attack, params={"hits": 0})
        self.assertEqual(battle.actors["b"].hp, 800)
        self.assertEqual(sum(e.kind is EventKind.ACTION_HIT for _,e in battle.events), 3)

    def test_logging_does_not_change_state(self):
        def scenario(**kwargs):
            battle = self.make_party(seed=42, natural_regen=True, **kwargs)
            battle.schedule_damage(-3, None, 700)
            battle.schedule_action(0, "a", PARTY)
            battle.schedule_dot(1, "b", 40, 7)
            return battle.run(10)
        observed = []
        full = scenario()
        preview = scenario(record_events=False, observe_kinds={EventKind.HP_CHANGED},
                           observer=lambda b,e: observed.append((b.now,e.hp_after)))
        self.assertEqual(preview.events, [])
        self.assertEqual(observed, [(t,e.hp_after) for t,e in full.events if e.kind is EventKind.HP_CHANGED])
        self.assertEqual([a.hp for a in full.actors.values()], [a.hp for a in preview.actors.values()])


if __name__ == "__main__":
    unittest.main()
