"""Regression coverage for shared effects, cached attributes and reactive status rules."""
import unittest

from src.engine.models import Actor
from src.engine.battle import Battle
from src.skills.dsl.book import SkillBook
from src.skills.dsl.effects import (apply, barrier, buff, delayed, ground_hot, heal, hot, mit, periodic_damage,
                                   remove, settle, status)
from src.skills.dsl.formulas import previous_heal_fraction
from src.skills.dsl.model import CastModifier, Direction, EventKind, HealingModifier, Kind, Mitigation, Target, Trigger
from src.skills.dsl.triggers import action, action_filter, on, received

BOOK = SkillBook("test")
CURE = BOOK.spell("Cure", heal(100))
OUT = Direction.OUTGOING
IN = Direction.INCOMING


class StatusRulesTests(unittest.TestCase):
    def party(self, **kwargs):
        return Battle((Actor("a", "test", 1000, 2), Actor("b", "test", 1000, 1)),
                      tick_phase=1000, **kwargs)

    def test_cached_attributes_refresh_and_snapshot(self):
        b = self.party()
        a, t = b.actors
        amp = BOOK.ability("amp", buff("all", 3, HealingModifier(OUT, 1.2)),
                           buff("spell", 5, HealingModifier(OUT, 1.5, action_filter(kind=Kind.SPELL))),
                           buff("physical", 4, Mitigation(.8, "physical")))
        b.cast(a, amp)
        b.cast(t, BOOK.ability("incoming", buff("inc", 2, HealingModifier(IN, 1.1))))
        b.cast(a, BOOK.ability("regen", hot("hot", 50, 8)), t)
        b.prepare_damage(t, 100, statuses=(periodic_damage(30, 5000, "dot"),))
        self.assertAlmostEqual(a.healing_multiplier(OUT, CURE), 1.8)
        self.assertEqual(a.damage_factors, {"magic": 1., "physical": .8})
        self.assertAlmostEqual(t.hot_total, 132)
        self.assertEqual(t.dot_total, 30)
        b.run(3000)
        self.assertAlmostEqual(a.healing_multiplier(OUT, CURE), 1.5)
        self.assertAlmostEqual(t.hot_total, 132)
        b.run(5000)
        self.assertEqual(t.dot_total, 0)
        self.assertEqual(a.healing_multiplier(OUT, CURE), 1)
        self.assertEqual(a.damage_factors, {"magic": 1., "physical": 1.})
        b.run(8000)
        self.assertEqual(t.hot_total, 0)

    def test_cached_and_conditional_modifiers_and_once_per_cast(self):
        b = self.party()
        a, t = b.actors
        cure = BOOK.spell("Group Cure", heal(100, Target.PARTY))
        flags = BOOK.ability("flags", buff("one", 10, HealingModifier(OUT, 2,
                             action_filter(ids=(cure.id,)), consume=1), stacks=1))
        b.cast(a, flags)
        b.cast(a, CURE)
        b.cast(a, cure)
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED],
                         [200, 400, 400])
        self.assertFalse(a.statuses)
        self.assertFalse(a.conditional_healing)

    def test_heal_crit_shield_conflict_and_consumption_order(self):
        b = self.party(crit_rate=1)
        a, t = b.actors
        shield = BOOK.spell("Adlo", heal(100), barrier("galvanize", previous_heal_fraction(2), 30,
                            barrier_group="gcd"),
                            barrier("catalyze", previous_heal_fraction(1, critical_only=True), 30))
        # Pure shield does not roll crit, but the two heal-derived shields share it.
        b.cast(a, BOOK.ability("pure", barrier("divine_benison", 50, 20)), t)
        b.cast(a, shield, t)
        expected = int(200*a.crit_multiplier)
        self.assertEqual(t.shield_total, 100+expected*3)
        self.assertEqual([s.spec.id for s in t.shields], ["divine_benison","catalyze","galvanize"])
        b.prepare_damage(t, 150)
        self.assertEqual(t.hp, 1000)
        self.assertEqual(t.shield_total, expected*3-50)
        self.assertNotIn("divine_benison", {s.spec.id for s in t.statuses.values()})
        b.cast(a, BOOK.spell("small", barrier("galvanize", 10, 10, barrier_group="gcd")), t)
        self.assertEqual(t.shield_total, expected*3-50)
        b.cast(a, BOOK.spell("overwrite", barrier("eukrasian_diagnosis", 10, 10, barrier_group="gcd")), t)
        self.assertEqual(t.shield_total, expected-50+20)
        b.prepare_damage(t, 1_000)
        self.assertEqual(t.shield_total, 0)
        self.assertEqual(t.hp, expected-50+20)

    def test_cast_flags_and_conversion(self):
        b = self.party()
        a, t = b.actors
        cure = BOOK.spell("Shield Cure", heal(100), barrier("shield", previous_heal_fraction(1), 10))
        gate = action_filter(ids=(cure.id,))
        b.cast(a, BOOK.ability("Recitation", buff("crit", 10, CastModifier(gate, force_crit=True, free_cost=True), stacks=1)))
        b.cast(a, cure, t, {"critical": False})
        expected = int(200*a.crit_multiplier)
        self.assertEqual(t.shield_total, expected)
        self.assertFalse(a.statuses)
        self.assertIsNone([e for _,e in b.events if e.kind is EventKind.ACTION_RESOLVED][-1].cost)
        b.prepare_damage(t, 600)
        b.cast(a, BOOK.ability("Conversion", buff("convert", 10, CastModifier(gate, convert_barrier=True), stacks=1)))
        b.cast(a, cure, t)
        self.assertEqual(t.shield_total, 0)
        self.assertEqual(t.hp, min(1000, 1000-max(0,600-expected)+400))

    def test_conversion_preserves_both_crit_derived_shields(self):
        b = self.party()
        a, t = b.actors
        a.potency, a.crit_multiplier = 1, 1.5
        t.base_hp = t.max_hp = t.hp = 5000
        cure = BOOK.spell("Adlo with two shields", heal(300),
                          barrier("galvanize", previous_heal_fraction(1.8), 30),
                          barrier("catalyze", previous_heal_fraction(1.8, critical_only=True), 30))
        b.cast(a, BOOK.ability("ET", buff("et", 15, CastModifier(
            action_filter(ids=(cure.id,)), convert_barrier=True), stacks=1)))
        b.prepare_damage(t, 3000)
        b.cast(a, cure, t, {"critical": True})
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED],
                         [450, 810, 810])
        self.assertEqual(t.hp, 4070)
        self.assertEqual(t.shield_total, 0)

    def test_live_trigger_does_not_inherit_placement_crit(self):
        b = self.party(crit_rate=0)
        a, t = b.actors
        linked = status("live", None, rules=(on(action(hit=True), heal(100)),))
        b.cast(a, BOOK.ability("Link", apply(linked, Target.SELF)), params={"critical": True})
        attack = BOOK.skill("Attack", Kind.SPELL, tags=("attack",))
        for _ in range(3):
            b.cast(a, attack)
        b.run(600)
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED],
                         [200, 200, 200])

    def test_guaranteed_snapshot_crit_survives_expired_cast_modifier(self):
        b = self.party(crit_rate=0)
        a,t = b.actors
        regen = BOOK.spell("Guaranteed Regen",hot("regen",100,5))
        b.cast(a, BOOK.ability("Recite",buff("recite",1, CastModifier(
            action_filter(ids=(regen.id,)),force_crit=True),stacks=1)))
        b.cast(a,regen,t,{"critical":False})
        self.assertFalse(a.statuses)
        b.run(4000)
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED],
                         [int(200*a.crit_multiplier)]*2)
        self.assertEqual(t.hot_total,200)  # Base, noncritical snapshot total.

    def test_tick_totals_match_individually_rounded_snapshots(self):
        b = self.party()
        a,t = b.actors
        b.cast(t, BOOK.ability("Fractional", hot("one",10.6,5), hot("two",10.6,5)))
        b.prepare_damage(t, 100, statuses=(periodic_damage(10.6,5000,"dot1"),
                                          periodic_damage(10.6,5000,"dot2")))
        self.assertEqual((t.hot_total,t.dot_total),(20,20))
        b.run(1000)
        heals = sum(e.amount for time,e in b.events if time==1000 and e.kind is EventKind.HEAL_RESOLVED)
        damage = sum(e.amount for time,e in b.events if time==1000 and e.kind is EventKind.DAMAGE_RECEIVED)
        self.assertEqual((heals,damage),(t.hot_total,t.dot_total))

    def test_packet_followups_finish_before_reactions(self):
        b = self.party()
        a,t = b.actors
        snapshots = []
        followup = status("followup",5)
        other = status("other",5)
        def inspect(ctx):
            snapshots.append(tuple(tuple(sorted(s.spec.id for s in actor.statuses.values()))
                                   for actor in ctx.battle.actors))
        reaction = status("react",5,rules=(on(received(),inspect), on(
            Trigger(EventKind.APPLY,lambda s,e:e.name in ("followup","other")), inspect)))
        b.cast(a, BOOK.ability("Watch",apply(reaction,Target.SELF)))
        b.prepare_damage(None,100,statuses=(followup,other))
        expected = (("followup","other","react"),("followup","other"))
        self.assertEqual(snapshots,[expected]*5)

    def test_replaced_ground_initial_heal_excludes_own_aura(self):
        b = self.party()
        a,t = b.actors
        ground = BOOK.ability("Ground", ground_hot("field",100,15,HealingModifier(IN,1.1)))
        b.cast(a, ground)
        b.cast(a, ground)
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.HEAL_RESOLVED],
                         [200,200,200,200])

    def test_reactive_delay_and_group_packet(self):
        snapshots = []
        b = self.party(observer=lambda b,e: snapshots.append(tuple(a.hp for a in b.actors)),
                       observe_kinds={EventKind.DAMAGE_RECEIVED})
        a,t = b.actors
        bell = status("bell", 10, stacks=2, rules=(on(received(), heal(100, Target.PARTY), consume=1),))
        b.cast(a, BOOK.ability("Bell", apply(bell, Target.SELF), heal_delay=.6))
        b.prepare_damage(None, 600)
        self.assertEqual(snapshots, [(400,400),(400,400)])
        self.assertEqual((a.hp,t.hp),(400,400))
        b.run(599)
        self.assertEqual((a.hp,t.hp),(400,400))
        b.run(600)
        self.assertEqual((a.hp,t.hp),(600,600))
        self.assertEqual(a.statuses["bell","a"].stacks, 1)

    def test_next_hit_reservation_and_dot_snapshot(self):
        b = self.party()
        a,t = b.actors
        skill = BOOK.ability("parry", apply(status("parry", 10, modifiers=(Mitigation(.5,next_hit=True),),
                             rules=(on(received(reserved=True),remove()),)),Target.SELF))
        b.cast(a,skill)
        b.prepare_damage(a, 100, delay=2000, statuses=(periodic_damage(30,5000,"dot"),))
        b.prepare_damage(a, 100, delay=500)
        b.run(2000)
        self.assertEqual(a.hp,850)
        self.assertNotIn(("parry","a"),a.statuses)
        b.run(4000)
        self.assertEqual(a.hp,820)

    def test_multiple_followup_statuses_and_release(self):
        b = self.party()
        a,t = b.actors
        debuff = status("debuff",5)
        b.prepare_damage(t, 100, statuses=(periodic_damage(30,5000,"dot"),debuff))
        trace = [(e.kind,e.name) for _,e in b.events]
        self.assertEqual(trace, [(EventKind.DAMAGE_RECEIVED,"Damage"),(EventKind.APPLY,"dot"),
                                 (EventKind.APPLY,"debuff")])
        release = status("release", 10, rules=(on(EventKind.RELEASE,heal(100)),))
        b.cast(a, BOOK.ability("Hold",apply(release,Target.SELF)))
        b.prepare_damage(a,300)
        b.cast(a, BOOK.ability("Release",settle("release")))
        self.assertEqual(a.hp,900)
        self.assertNotIn(("release","a"),a.statuses)

    def test_max_hp_refresh_floor_and_lethal(self):
        b = self.party()
        a,t = b.actors
        hp = BOOK.ability("HP",apply(status("max",4,max_hp_ratio=.2),Target.SELF))
        b.cast(a,hp)
        self.assertEqual((a.hp,a.max_hp),(1200,1200))
        b.prepare_damage(a,200)
        b.cast(a,hp)
        self.assertEqual((a.hp,a.max_hp),(1000,1200))
        b.run(4000)
        self.assertEqual((a.hp,a.max_hp),(1000,1000))
        floor = status("floor",4,hp_floor=1)
        save = status("save",4,rules=(on(Trigger(EventKind.LETHAL,lambda s,e:e.target is s.holder),
                                           apply(floor,Target.SELF),remove()),))
        b.cast(a,BOOK.ability("Save",apply(save,Target.SELF)))
        b.prepare_damage(a,3000)
        self.assertEqual(a.hp,1)
        b.run(8000)
        b.prepare_damage(a,5)
        self.assertEqual(a.hp,0)
        self.assertFalse(a.statuses)

    def test_channel_relative_tick_and_action_subscription(self):
        b = self.party(record_events=False)
        a,t = b.actors
        b.prepare_damage(a,900)
        channel = status("channel",6,rules=(on(EventKind.CHANNEL_TICK,heal(50)),))
        hit = status("hit",10,rules=(on(action(filter=action_filter(kind=Kind.WEAPONSKILL),hit=True),
                                      heal(50),cooldown=1),))
        b.cast(a,BOOK.ability("Channel",apply(channel,Target.SELF),apply(hit,Target.SELF)))
        b.cast(a,BOOK.skill("Hit",Kind.WEAPONSKILL,tags=("attack",)),params={"hits":2})
        b.run(600)
        self.assertEqual(a.hp,200)
        b.run(6000)
        self.assertEqual(a.hp,400)
        self.assertNotIn(("channel","a"),a.statuses)
        self.assertEqual(b.events,[])

    def test_delayed_threshold_once(self):
        b = self.party()
        a,t = b.actors
        b.cast(a,BOOK.ability("Delayed",delayed("excog",200,10,threshold=.5)),t)
        b.prepare_damage(t,600)
        b.prepare_damage(t,100)
        self.assertEqual(t.hp,300)
        b.run(600)
        self.assertEqual(t.hp,700)
        b.run(10000)
        self.assertEqual(t.hp,700)


if __name__ == "__main__":
    unittest.main()
