import unittest
from dataclasses import FrozenInstanceError

from src.engine.combat import Actor, Battle, EventKind
from src.skills import CATALOG, JOBS
from src.skills.dsl import heal, skill, SPELL, SELECTED

def actors(job="whm", hp=100000, potency=10):
    return (Actor("caster",job,hp,potency),Actor("target","war",hp,potency),
            Actor("other","mnk",hp,potency))

def cast(battle,time,name,target="target",**params):
    job=battle.actors["caster"].job
    battle.schedule_action(time,"caster",CATALOG.resolve(job,name),target,**params)

def heals(battle,*,target=None):
    return [(time,e.amount,e.skill.id if e.skill else None) for time,e in battle.events
            if e.kind is EventKind.HEAL_RESOLVED and (not target or e.target.id==target)]

class RegistryTests(unittest.TestCase):
    def test_catalog_and_legacy_aliases(self):
        self.assertEqual(len(JOBS),21)
        self.assertGreater(len(CATALOG.by_id),900)
        self.assertGreaterEqual(sum(bool(x.effects) for x in CATALOG.by_id.values()),190)
        self.assertEqual(CATALOG.resolve("WhiteMage","CureII").id,"whm.cure_ii")
        self.assertEqual(CATALOG.resolve("Sage","EkurasianDignosis").id,"sge.eukrasian_diagnosis")
        self.assertEqual(CATALOG.resolve("Warrior","TrillOfBattle").id,"war.thrill_of_battle")
        with self.assertRaises(ValueError):
            CATALOG.resolve("whm","war.equilibrium")
        with self.assertRaises(FrozenInstanceError):
            CATALOG.resolve("whm","Cure").name="wrong"

    def test_all_modeled_actions_smoke(self):
        # Each isolated action must be executable without a job-specific runtime.
        for spec in CATALOG.by_id.values():
            if not spec.effects:
                continue
            with self.subTest(skill=spec.id):
                b=Battle(actors(spec.job),tick_phase=.5)
                cast(b,0,spec.id,duration=6,damage=1000)
                b.run(21)

class RuleTests(unittest.TestCase):
    def test_global_ticks_shared_between_distinct_hots_and_dot(self):
        b=Battle(actors(),tick_phase=.5)
        cast(b,0,"Regen","target")
        cast(b,1,"Regen","other")
        b.schedule_dot(0,"target",2000,9)
        b.run(7)
        self.assertEqual([x[0] for x in heals(b,target="target")],[500,3500,6500])
        self.assertEqual([x[0] for x in heals(b,target="other")],[3500,6500])
        self.assertEqual([t for t,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                         [500,3500,6500])

    def test_explicit_full_hp(self):
        a,t,o=actors()
        b=Battle((a,t,o),tick_phase=.5)
        t.hp=1
        cast(b,0,"Benediction")
        b.run(0)
        self.assertEqual(t.hp,t.max_hp)
        self.assertEqual(heals(b,target="target")[0][1],99999)

    def test_bell_cooldown_and_release(self):
        b=Battle(actors(),tick_phase=.5)
        cast(b,0,"Liturgy of the Bell","caster")
        for t in (1,1.2,2.1):
            b.schedule_damage(t,"caster",3000)
        cast(b,3,"Close Bell","caster")
        b.run(22)
        self.assertEqual([x[:2] for x in heals(b,target="other")],[(1000,4000),(2100,4000),(3000,6000)])

    def test_excogitation_immediate_and_once(self):
        a,t,o=actors("sch")
        t.hp=50000
        b=Battle((a,t,o),tick_phase=.5)
        cast(b,0,"Excogitation")
        b.run(46)
        self.assertEqual(heals(b,target="target"),[(0,8000,"sch.excogitation")])

    def test_recitation_delayed_crit_and_cost(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Recitation","caster")
        cast(b,1,"Excogitation","target")
        b.schedule_damage(2,"target",60000)
        b.run(50)
        self.assertEqual(heals(b,target="target"),[(2000,12800,"sch.excogitation")])
        e=next(e for _,e in b.events if e.kind is EventKind.ACTION_RESOLVED and e.skill.id=="sch.excogitation")
        self.assertIsNone(e.cost)

    def test_emergency_tactics_and_critical_barrier(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Recitation","caster")
        cast(b,1,"Emergency Tactics","caster")
        cast(b,2,"Adloquium")
        b.run(2)
        self.assertEqual(sum(x[1] for x in heals(b,target="target")),4800+8640*2)
        self.assertFalse(any(s.barrier for s in b.actors["target"].statuses.values()))

    def test_deployment_preserves_source_shield_and_remaining_value(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Adloquium")
        b.schedule_damage(1,"target",1000)
        cast(b,2,"Deployment Tactics")
        b.run(2)
        t=b.actors["target"]
        self.assertEqual(next(s.barrier for s in t.statuses.values() if s.barrier),4400)
        self.assertEqual(next(s.barrier for s in b.actors["other"].statuses.values() if s.barrier),4400)

    def test_zoe_consumes_once_per_group(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Zoe","caster")
        cast(b,1,"Druochole")
        cast(b,2,"Prognosis")
        cast(b,3,"Prognosis")
        b.run(3)
        self.assertEqual([x[:2] for x in heals(b,target="other")],[(2000,4500),(3000,3000)])

    def test_kardia_and_soteria(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Kardia")
        cast(b,1,"Soteria","caster")
        for t in range(2,7):
            cast(b,t,"Dyskrasia II","caster",hits=3)
        b.run(7)
        self.assertEqual([v for _,v,_ in heals(b,target="target")],[2890]*4+[1700])

    def test_haima_and_pepsis(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Haima")
        b.schedule_damage(1,"target",3000)
        b.schedule_damage(2,"target",3000)
        b.run(16)
        self.assertEqual(heals(b,target="target"),[(15000,4500,"sge.haima")])
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Eukrasian Diagnosis")
        cast(b,1,"Pepsis")
        b.run(1)
        self.assertEqual([x[:2] for x in heals(b,target="target")],[(0,3000),(1000,4500)])
        self.assertFalse(any(s.barrier for s in b.actors["target"].statuses.values()))
        self.assertEqual(heals(b,target="other"),[])

    def test_pepsis_only_consumes_casters_barriers(self):
        a,t,o=actors("sge")
        o.job="sge"
        b=Battle((a,t,o),tick_phase=.5)
        b.schedule_action(0,"other",CATALOG.resolve("sge","Eukrasian Diagnosis"),"target")
        cast(b,1,"Pepsis")
        b.run(2)
        self.assertEqual(len(heals(b,target="target")),1)
        self.assertTrue(any(s.barrier for s in t.statuses.values()))

    def test_earthly_star_phase_and_horoscope_upgrade(self):
        b=Battle(actors("ast"),tick_phase=.5)
        cast(b,0,"Earthly Star")
        cast(b,11,"Stellar Detonation")
        cast(b,12,"Horoscope")
        cast(b,13,"Helios")
        cast(b,14,"Close Horoscope")
        b.run(45)
        self.assertEqual([x[:2] for x in heals(b,target="target")],
                         [(11000,7200),(13000,4000),(14000,4000)])

    def test_macrocosmos_and_synastry(self):
        b=Battle(actors("ast"),tick_phase=.5)
        cast(b,0,"Macrocosmos")
        b.schedule_damage(1,"target",10000)
        cast(b,2,"Microcosmos")
        cast(b,3,"Synastry")
        cast(b,4,"Benefic II","other")
        b.run(4)
        self.assertEqual([x[:2] for x in heals(b,target="target")],
                         [(2000,7000),(4000,3200)])

    def test_arcane_crest_and_tengentsu(self):
        b=Battle(actors("rpr"),tick_phase=.5)
        cast(b,0,"Arcane Crest","caster")
        b.schedule_damage(1,"caster",10000)
        b.run(5)
        self.assertEqual(heals(b,target="target"),[(3500,500,"rpr.arcane_crest")])
        b=Battle(actors("sam"),tick_phase=.5)
        cast(b,0,"Tengentsu","caster")
        b.schedule_damage(1,"caster",1000)
        b.run(4)
        self.assertEqual(heals(b,target="caster"),[(3500,2000,"sam.tengentsu")])

    def test_bloodwhetting_on_hits_not_timers(self):
        b=Battle(actors("war"),tick_phase=.5)
        cast(b,0,"Bloodwhetting","caster")
        cast(b,1,"Overpower","caster",hits=3)
        cast(b,9,"Overpower","caster",hits=3)
        b.run(10)
        self.assertEqual(len(heals(b,target="caster")),3)

    def test_living_dead_transition(self):
        b=Battle(actors("drk",hp=10000),tick_phase=.5)
        cast(b,0,"Living Dead","caster")
        b.schedule_damage(1,"caster",15000)
        cast(b,2,"Hard Slash","caster")
        b.run(12)
        self.assertTrue(b.actors["caster"].alive)
        self.assertEqual(b.actors["caster"].hp,10000)
        b=Battle(actors("drk",hp=10000),tick_phase=.5)
        cast(b,0,"Living Dead","caster")
        b.schedule_damage(1,"caster",15000)
        b.run(12)
        self.assertFalse(b.actors["caster"].alive)

    def test_dance_partner_two_pulses(self):
        b=Battle(actors("dnc"),tick_phase=.5)
        cast(b,0,"Closed Position")
        cast(b,1,"Curing Waltz","caster")
        b.run(1)
        self.assertEqual([v for _,v,_ in heals(b,target="other")],[3000,3000])

    def test_max_hp_restores_and_expires(self):
        b=Battle(actors("war"),tick_phase=.5)
        cast(b,0,"Thrill of Battle","caster")
        b.run(0)
        self.assertEqual(b.actors["caster"].max_hp,120000)
        b.run(11)
        self.assertEqual(b.actors["caster"].max_hp,100000)
        self.assertEqual(b.actors["caster"].hp,100000)

    def test_raid_snapshot_shields_at_impact(self):
        b=Battle(actors("whm"),tick_phase=.5)
        b.schedule_raid_damage(0,2,"target",10000,"magic")
        cast(b,1,"Divine Benison","target")
        b.run(2)
        self.assertEqual(b.actors["target"].hp,95000)

    def test_lifesteal_does_not_invent_fraction(self):
        b=Battle(actors("mnk"),tick_phase=.5,lifesteal_fractions={"mnk.bloodbath":.25})
        cast(b,0,"Bloodbath","caster")
        cast(b,1,"Bootshine","caster",damage=10000)
        b.run(2)
        self.assertEqual(heals(b,target="caster"),[(1000,2500,"mnk.bloodbath")])
        b=Battle(actors("mnk"),tick_phase=.5)
        cast(b,0,"Bloodbath","caster")
        cast(b,1,"Bootshine","caster")
        b.run(2)
        self.assertTrue(b.diagnostics)
        self.assertFalse(heals(b))

if __name__=="__main__":
    unittest.main()
