"""Mechanism, catalog and full-versus-preview regression tests for the healing engine."""
import unittest
from dataclasses import FrozenInstanceError, replace

from src.engine.combat import Actor, Battle, CombatEvent, EventKind
from src.skills import CATALOG, JOBS
from src.skills.dsl import SkillBook, heal, skill, SPELL, SELECTED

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
        self.assertLess(len(CATALOG.by_id),250)
        self.assertFalse(any(s.id.endswith(".bloodbath") for s in CATALOG.by_id.values()))
        self.assertGreaterEqual(sum(bool(x.effects) for x in CATALOG.by_id.values()),190)
        self.assertEqual(CATALOG.resolve("war","GCD").category.value,"weaponskill")
        self.assertEqual(CATALOG.resolve("sge","GCD").category.value,"spell")
        with self.assertRaises(ValueError):
            CATALOG.resolve("war","Overpower")
        self.assertEqual(CATALOG.resolve("WhiteMage","CureII").id,"whm.cure_ii")
        self.assertEqual(CATALOG.resolve("Sage","EkurasianDignosis").id,"sge.eukrasian_diagnosis")
        self.assertEqual(CATALOG.resolve("Warrior","TrillOfBattle").id,"war.thrill_of_battle")
        with self.assertRaises(ValueError):
            CATALOG.resolve("whm","war.equilibrium")
        with self.assertRaises(FrozenInstanceError):
            CATALOG.resolve("whm","Cure").name="wrong"

    def test_configured_job_defaults(self):
        tank = CATALOG.job("war")
        scholar = CATALOG.job("sch")
        self.assertEqual((tank.physical_defense,tank.magic_defense),(.48,.48))
        self.assertEqual((scholar.physical_defense,scholar.magic_defense),(.84,.73))
        self.assertEqual((scholar.gcd_potency,scholar.ether_potency),(295,100))
        self.assertEqual(CATALOG.resolve("whm","Cure").heal_delay_ms,600)
        self.assertEqual(SkillBook("whm").ability("Test",heal_delay=.85).heal_delay_ms,850)

    def test_skillbook_names_and_explicit_keys(self):
        book = SkillBook("whm")
        spec = book.spell("Cure II",heal(800),single=True)
        self.assertEqual(spec.id,"whm.cure_ii")
        self.assertEqual(spec.cost,"gcd")
        self.assertIn("single_heal_spell",spec.tags)
        self.assertEqual(book.ability("Earth's Reply").id,"whm.earths_reply")
        @book.handler("Renamed Action",key="legacy_key")
        def unrelated_function_name(ctx):
            ctx.heal(100)
        self.assertEqual(unrelated_function_name.id,"whm.legacy_key")
        self.assertEqual(unrelated_function_name.name,"Renamed Action")
        self.assertEqual(CATALOG.resolve("pld","Last Bastion").id,"pld.limit_break_3")
        with self.assertRaises(ValueError):
            book.ability("")

    def test_all_modeled_actions_smoke(self):
        # Each isolated action must be executable without a job-specific runtime.
        for spec in CATALOG.by_id.values():
            if not spec.effects:
                continue
            with self.subTest(skill=spec.id):
                b=Battle(actors(spec.job),tick_phase=.5)
                cast(b,1,spec.id,duration=6)
                b.run(22)
                self.assertTrue(any(e.kind is EventKind.ACTION_RESOLVED and e.skill.id == spec.id
                                    for _,e in b.events))

class RuleTests(unittest.TestCase):
    def test_configured_pet_and_critical_multipliers(self):
        b=Battle(actors("smn"),tick_phase=.5)
        cast(b,0,"Everlasting Flight","caster",critical=True)
        b.run(.5)
        self.assertEqual([v for _,v,_ in heals(b,target="target")],[1520])

    def test_random_critical_heals_and_ticks_are_seeded(self):
        def simulate(rate, *, preview=False):
            observed=[]
            def observe(b,e):
                observed.append((b.now,e.target.id,e.amount))
            b=Battle(actors("whm"),seed=42,crit_rate=rate,natural_regen=True,
                     record_events=not preview,observer=observe,
                     observe_kinds=(EventKind.HEAL_RESOLVED,))
            for t in range(4):
                cast(b,t,"Medica")
            for t in range(4,7):
                cast(b,t,"Regen",("caster","target","other")[t-4])
            b.run(25)
            return observed,b.tick_phase,b.regen_phases

        conservative=simulate(0)
        random=simulate(.5)
        self.assertEqual(random,simulate(.5,preview=True))
        self.assertEqual(random,simulate(.5))
        self.assertEqual(random[1:],conservative[1:])
        self.assertEqual({v for _,_,v in conservative[0]},{4000,2500})
        self.assertEqual({v for _,_,v in random[0]},{4000,6400,2500})
        # A single AoE and an individual HoT can contain independent crit outcomes.
        self.assertTrue(any(len({v for t,_,v in random[0] if t==time})>1
                            for time in range(0,4000,1000)))
        self.assertEqual({v for t,a,v in random[0] if a=="target" and t>6000},{2500,4000})

    def test_critical_override_and_pure_shields(self):
        b=Battle(actors("whm"),seed=1,crit_rate=1,tick_phase=.5)
        cast(b,0,"Divine Benison")
        cast(b,1,"Cure",critical=False)
        cast(b,2,"Cure")
        cast(b,3,"Regen",critical=False)
        b.run(4)
        self.assertEqual(b.actors["target"].statuses["divine_benison","caster"].barrier,5000)
        self.assertEqual([v for _,v,_ in heals(b,target="target")],[5000,8000,2500])

    def test_forced_critical_beats_manual_noncritical(self):
        b=Battle(actors("sch"),seed=1,crit_rate=0,tick_phase=.5)
        cast(b,0,"Recitation","caster")
        cast(b,1,"Adloquium",critical=False)
        b.run(1)
        self.assertEqual(b.actors["target"].statuses["catalyze","caster"].barrier,8640)

    def test_essential_dignity_hp_scaling(self):
        for hp, expected in ((100000,4000),(65000,6500),(30000,9000),(10000,9000)):
            with self.subTest(hp=hp):
                b=Battle(actors("ast"),tick_phase=.5)
                b.actors["target"].hp=hp
                cast(b,0,"Essential Dignity")
                b.run(0)
                self.assertEqual([v for _,v,_ in heals(b,target="target")],[expected])

    def test_fey_union_channel_and_toggle(self):
        for toggle, expected in ((False,[3000,6000]),(True,[3000])):
            b=Battle(actors("sch"),tick_phase=.5)
            cast(b,0,"Aetherpact",duration=6)
            if toggle:
                cast(b,4,"Aetherpact")
            b.run(7)
            self.assertEqual([(t,v) for t,v,_ in heals(b,target="target")],
                             [(t,2850) for t in expected])

    def test_earth_reply_heals_each_party_member_once(self):
        for damaged,expected in ((False,3000),(True,5000)):
            caster,target,other=actors("mnk")
            b=Battle((target,caster,other),tick_phase=.5)
            cast(b,0,"Riddle of Earth","caster")
            if damaged:
                b.schedule_damage(1,"caster",1000)
            cast(b,2,"Earth's Reply","caster")
            cast(b,3,"Earth's Reply","caster")
            b.run(3)
            for actor in (caster,target,other):
                self.assertEqual([v for _,v,key in heals(b,target=actor.id)
                                  if key=="mnk.earths_reply"],[expected])
            self.assertNotIn(("earths_rumination","caster"),caster.statuses)

    def test_ending_clears_dance_partner(self):
        b=Battle(actors("dnc"),tick_phase=.5)
        cast(b,0,"Closed Position")
        cast(b,1,"Curing Waltz","caster")
        cast(b,2,"Ending","caster")
        cast(b,3,"Curing Waltz","caster")
        b.run(3)
        self.assertEqual([t for t,_,_ in heals(b,target="other")],[1000,1000,3000])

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

    def test_countdown_and_independent_regen_phases(self):
        a,t,o=actors()
        for actor in (a,t,o):
            actor.hp=1000
        b=Battle((a,t,o),seed=1,tick_phase=.5,natural_regen=True)
        cast(b,0,"Cure","target")
        cast(b,-4,"Regen","target")
        b.schedule_dot(-4,"other",50,8)
        b.run(.5)
        b.run(5)
        self.assertEqual([t for t,e in b.events if e.label=="regen" and e.kind is EventKind.HEAL_RESOLVED],[-2500,500,3500])
        self.assertEqual([t for t,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                         [-2500,500,3500])
        self.assertEqual(len(set(b.regen_phases.values())),3)
        self.assertTrue(all(e.amount==1000 for _,e in b.events if e.name=="naturalHeal"))
        for id,phase in b.regen_phases.items():
            times=[t for t,e in b.events if e.name=="naturalHeal" and e.target.id==id]
            self.assertEqual(times,[x for x in range(-4000,5001) if x%3000==phase])
        with self.assertRaises(ValueError):
            cast(b,-1,"Cure")

    def test_ground_initial_pulse_live_aura_and_linger(self):
        a,t,o=actors()
        b=Battle((a,t,o),tick_phase=2)
        t.hp=1000
        cast(b,0,"Asylum")
        b.run(0)
        self.assertEqual([x[:2] for x in heals(b,target="target")],[(0,1000)])
        self.assertEqual(t.statuses["asylum_aura","caster"].expires_at,5000)
        b.run(24)
        self.assertEqual([x[:2] for x in heals(b,target="target")],
                         [(0,1000)]+[(x,1100) for x in range(2000,24000,3000)])
        self.assertNotIn(("asylum","caster"),t.statuses)
        self.assertEqual(t.statuses["asylum_aura","caster"].expires_at,28000)
        b.run(28)
        self.assertNotIn(("asylum_aura","caster"),t.statuses)

    def test_soil_linger_and_damage_breakdown(self):
        a,t,o=actors("sch")
        b=Battle((a,t,o),tick_phase=2)
        cast(b,0,"Sacred Soil")
        b.schedule_raid_damage(14,3,"target",1000,dot=dict(value=1000,duration=7))
        b.schedule_damage(18.9,"target",1000)
        b.schedule_damage(19,"target",1000)
        b.run(24)
        damage=[(time,e.raw_amount,e.reduced_pct,e.amount) for time,e in b.events
                if e.kind is EventKind.DAMAGE_RECEIVED and e.target is t]
        self.assertEqual(damage,[(17000,1000,.9,900),(17000,1000,.9,900),(18900,1000,.9,900),
                                 (19000,1000,1,1000),(20000,1000,.9,900),(23000,1000,.9,900)])
        # A global tick exactly at placement is not an extra initial heal.
        b=Battle(actors("sch"),tick_phase=0)
        cast(b,0,"Sacred Soil")
        b.run(0)
        self.assertEqual(len(heals(b,target="target")),1)

    def test_temperance_mitigation_refresh_lingers_after_healing_buff(self):
        for phase in (0,1,2.5):
            with self.subTest(phase=phase):
                a,t,o=actors()
                b=Battle((a,t,o),tick_phase=phase)
                cast(b,0,"Temperance")
                cast(b,19.9,"Cure")
                cast(b,20,"Cure")
                end=phase+((19999-round(phase*1000))//3000)*3+5
                b.schedule_damage(end-.001,"target",1000)
                b.schedule_damage(end,"target",1000)
                b.run(0)
                self.assertEqual(t.statuses["temperance_mit","caster"].expires_at,5000)
                b.run(20)
                self.assertNotIn(("temperance","caster"),a.statuses)
                self.assertEqual(t.statuses["temperance_mit","caster"].expires_at,round(end*1000))
                self.assertEqual([x[1] for x in heals(b,target="target")],[6000,5000])
                b.run(end)
                self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                                 [900,1000])
                self.assertNotIn(("temperance_mit","caster"),t.statuses)

    def test_damage_shield_breakdown(self):
        a,t,o=actors()
        t.magic_defense=.8
        b=Battle((a,t,o),tick_phase=.5)
        cast(b,0,"Aquaveil")
        cast(b,0,"Divine Benison")
        b.schedule_damage(1,"target",10000)
        b.run(1)
        e=next(e for _,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED)
        self.assertAlmostEqual(e.reduced_pct,.68)
        self.assertEqual((e.raw_amount,e.reduced_value,e.amount,e.effective),(10000,5000,1800,1800))

    def test_visible_states_and_combined_hidden_modifiers(self):
        a,t,o=actors("sge")
        b=Battle((a,t,o),tick_phase=2)
        cast(b,0,"Physis II")
        b.run(2)
        self.assertEqual({s.spec.id for s in t.statuses.values() if s.spec.display},
                         {"physis","physis_ii_heal"})
        self.assertEqual([x[1] for x in heals(b,target="target")],[1430])
        self.assertTrue(all(s.expires_at==15000 for s in t.statuses.values()))
        a,t,o=actors("rdm")
        b=Battle((a,t,o))
        cast(b,0,"Magick Barrier")
        b.run(0)
        self.assertEqual(len(t.statuses),1)
        self.assertEqual(len(next(iter(t.statuses.values())).spec.modifiers),2)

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
        self.assertEqual([x[:2] for x in heals(b,target="other")],[(1600,4000),(2700,4000),(3000,6000)])

    def test_excogitation_triggers_on_apply_and_once(self):
        a,t,o=actors("sch")
        t.hp=50000
        b=Battle((a,t,o),tick_phase=.5)
        cast(b,0,"Excogitation")
        b.run(46)
        self.assertEqual(heals(b,target="target"),[(600,8000,"sch.excogitation")])

    def test_recitation_delayed_crit_and_cost(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Recitation","caster")
        cast(b,1,"Excogitation","target")
        b.schedule_damage(2,"target",60000)
        b.run(50)
        self.assertEqual(heals(b,target="target"),[(2600,12800,"sch.excogitation")])
        e=next(e for _,e in b.events if e.kind is EventKind.ACTION_RESOLVED and e.skill.id=="sch.excogitation")
        self.assertIsNone(e.cost)

    def test_catalyze_inherits_healing_magic_bonus(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Dissipation","caster")
        cast(b,1,"Recitation","caster")
        cast(b,2,"Adloquium")
        b.run(2)
        self.assertEqual(heals(b,target="target"),[(2000,5760,"sch.adloquium")])
        shields=b.actors["target"].statuses
        self.assertEqual(shields["galvanize","caster"].barrier,10368)
        self.assertEqual(shields["catalyze","caster"].barrier,10368)

    def test_seraphism_spells_do_not_consume_recitation(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Seraphism","caster")
        cast(b,10,"Recitation","caster")
        cast(b,11,"Manifestation")
        b.run(11)
        caster=b.actors["caster"]
        shields=b.actors["target"].statuses
        self.assertEqual(shields["galvanize","caster"].barrier,6480)
        self.assertNotIn(("catalyze","caster"),shields)
        self.assertIn(("recitation","caster"),caster.statuses)
        cast(b,12,"Accession")
        cast(b,13,"Manifestation",critical=True)
        b.run(13)
        self.assertEqual(shields["galvanize","caster"].barrier,10368)
        self.assertEqual(shields["catalyze","caster"].barrier,10368)
        self.assertIn(("recitation","caster"),caster.statuses)
        cast(b,21,"Adloquium","other")
        b.run(21)
        self.assertNotIn(("recitation","caster"),caster.statuses)
        self.assertEqual(b.actors["other"].statuses["catalyze","caster"].barrier,8640)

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
        for actor in b.actors.values():
            shield=actor.statuses["galvanize","caster"]
            self.assertEqual((shield.barrier,shield.expires_at),(4400,30000))
        b.run(30)
        self.assertTrue(all(("galvanize","caster") not in actor.statuses
                            for actor in b.actors.values()))

    def test_barrier_priority_independent_of_application_order(self):
        for sch_time,drk_time in ((0,1),(1,0)):
            b=Battle((Actor("caster","sch",100000,10),Actor("drk","drk",100000,10),
                      Actor("target","war",100000,10)),tick_phase=.5)
            cast(b,sch_time,"Adloquium",critical=True)
            b.schedule_action(drk_time,"drk",CATALOG.resolve("drk","The Blackest Night"),"target")
            b.schedule_damage(2,"target",26000)
            b.run(2)
            shields=b.actors["target"].statuses
            self.assertNotIn(("the_blackest_night","drk"),shields)
            self.assertEqual(shields["catalyze","caster"].barrier,7640)
            self.assertEqual(shields["galvanize","caster"].barrier,8640)

    def test_competing_healer_barrier_replacement(self):
        b=Battle((Actor("caster","sch",100000,10),Actor("sge","sge",100000,10),
                  Actor("target","war",100000,10)),tick_phase=.5)
        cast(b,0,"Adloquium")
        b.schedule_action(1,"sge",CATALOG.resolve("sge","Eukrasian Prognosis II"),"target")
        b.run(1)
        shields=b.actors["target"].statuses
        self.assertNotIn(("galvanize","caster"),shields)
        self.assertEqual(shields["eukrasian_prognosis","sge"].barrier,3600)
        b.schedule_action(2,"sge",CATALOG.resolve("sge","Eukrasian Diagnosis"),"target")
        cast(b,3,"Adloquium",critical=True)
        b.schedule_action(4,"sge",CATALOG.resolve("sge","Eukrasian Prognosis II"),"target")
        b.run(4)
        self.assertEqual(shields["eukrasian_diagnosis","sge"].barrier,5400)
        self.assertEqual(shields["catalyze","caster"].barrier,8640)
        self.assertNotIn(("galvanize","caster"),shields)
        self.assertNotIn(("eukrasian_prognosis","sge"),shields)

    def test_same_barrier_uses_remaining_value_across_sources(self):
        b=Battle((Actor("caster","sch",100000,10),Actor("other","sch",100000,5),
                  Actor("target","war",100000,10)),tick_phase=.5)
        cast(b,0,"Adloquium")
        b.schedule_action(1,"other",CATALOG.resolve("sch","Adloquium"),"target")
        b.run(1)
        shields=b.actors["target"].statuses
        self.assertEqual(shields["galvanize","caster"].barrier,5400)
        self.assertNotIn(("galvanize","other"),shields)
        b.schedule_damage(2,"target",4000)
        b.schedule_action(3,"other",CATALOG.resolve("sch","Adloquium"),"target")
        b.run(3)
        self.assertNotIn(("galvanize","caster"),shields)
        self.assertEqual(shields["galvanize","other"].barrier,2700)

    def test_seraphic_veil_and_consolation_share_barrier(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,0,"Consolation")
        b.run(0)
        shields=b.actors["target"].statuses
        value=shields["seraphic_veil","caster"].barrier
        cast(b,1,"Seraphic Veil")
        b.run(1)
        self.assertEqual(shields["seraphic_veil","caster"].barrier,value)
        self.assertEqual(sum(bool(s.barrier) for s in shields.values()),1)

    def test_haima_priority_refills_only_after_current_hit(self):
        b=Battle((Actor("caster","sge",100000,10),Actor("whm","whm",100000,10),
                  Actor("target","war",100000,10)),tick_phase=.5)
        b.schedule_action(0,"whm",CATALOG.resolve("whm","Divine Benison"),"target")
        cast(b,1,"Haima")
        b.schedule_damage(2,"target",4000)
        b.run(2)
        shields=b.actors["target"].statuses
        self.assertEqual(shields["haima","caster"].barrier,3000)
        self.assertEqual(shields["haima_stacks",""].stacks,4)
        self.assertEqual(shields["divine_benison","whm"].barrier,4000)

    def test_haima_overwrite_keeps_one_matching_stack_window(self):
        b=Battle((Actor("caster","sge",100000,10),Actor("other","sge",100000,5),
                  Actor("target","war",100000,10)),tick_phase=.5)
        cast(b,0,"Haima")
        b.schedule_action(1,"other",CATALOG.resolve("sge","Haima"),"target")
        b.run(1)
        shields=b.actors["target"].statuses
        self.assertEqual(shields["haima_stacks",""].source.id,"caster")
        b.schedule_damage(2,"target",2000)
        b.schedule_action(3,"other",CATALOG.resolve("sge","Haima"),"target")
        b.run(3)
        self.assertNotIn(("haima","caster"),shields)
        self.assertEqual(shields["haima_stacks",""].source.id,"other")
        b.schedule_damage(4,"target",1500)
        b.run(18)
        self.assertEqual(heals(b,target="target"),[(18000,3000,"sge.haima")])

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
        b.run(4.6)
        self.assertEqual([x[:2] for x in heals(b,target="target")],
                         [(2000,7000),(4600,3200)])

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
        cast(b,1,"GCD","caster",hits=3)
        cast(b,9,"GCD","caster",hits=3)
        b.run(10)
        self.assertEqual(len(heals(b,target="caster")),3)

    def test_living_dead_transition(self):
        b=Battle(actors("drk",hp=10000),tick_phase=.5)
        cast(b,0,"Living Dead","caster")
        b.schedule_damage(1,"caster",15000)
        cast(b,2,"GCD","caster")
        b.run(12)
        self.assertGreater(b.actors["caster"].hp,0)
        self.assertEqual(b.actors["caster"].hp,10000)
        b=Battle(actors("drk",hp=10000),tick_phase=.5)
        cast(b,0,"Living Dead","caster")
        b.schedule_damage(1,"caster",15000)
        b.run(12)
        self.assertEqual(b.actors["caster"].hp,0)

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

    def test_energy_drain_uses_fixed_healing_potency(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,1,"Energy Drain","target")
        b.run(1)
        self.assertEqual(heals(b,target="caster"),[(1000,330,"sch.energy_drain")])
        self.assertFalse(heals(b,target="target"))
        self.assertIsNone(CATALOG.resolve("sch","Energy Drain").cost)
        with self.assertRaises(ValueError):
            CATALOG.resolve("drg","Life Surge")

    def test_raid_damage_batch_is_order_independent(self):
        for reverse in (False,True):
            a,t,o=actors("whm")
            b=Battle((o,t,a) if reverse else (a,t,o),tick_phase=.5)
            cast(b,0,"Liturgy of the Bell","caster")
            b.schedule_raid_damage(1,1,None,10000)
            b.run(2)
            self.assertEqual([x.hp for x in (a,t,o)],[90000]*3)
            b.run(2.6)
            self.assertEqual([x.hp for x in (a,t,o)],[94000]*3)

    def test_threshold_uses_hp_at_impact_not_after_another_heal(self):
        a,t,o=actors("whm")
        o.job="sch"
        b=Battle((a,t,o),tick_phase=.5)
        cast(b,0,"Liturgy of the Bell","caster")
        b.schedule_action(0,"other",CATALOG.resolve("sch","Excogitation"),"target")
        b.schedule_damage(1,None,51000)
        b.run(1)
        self.assertEqual(t.hp,49000)
        b.run(1.6)
        self.assertEqual(t.hp,61000)
        self.assertTrue(any(e.skill and e.skill.id=="sch.excogitation" and
                            e.kind is EventKind.HEAL_RESOLVED for _,e in b.events))

    def test_attack_gcd_hit_counts(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Kardia")
        cast(b,1,"GCD","caster",hits=0)
        cast(b,2,"GCD","caster",hits=3)
        cast(b,3,"Diagnosis")
        b.run(3)
        self.assertEqual([x[0] for x in heals(b,target="target")],[2600,3000])
        b=Battle(actors("war"),tick_phase=.5)
        cast(b,0,"Bloodwhetting","caster")
        cast(b,1,"GCD","caster",hits=0)
        cast(b,2,"GCD","caster",hits=3)
        b.run(3)
        self.assertEqual([v for _,v,_ in heals(b,target="caster")],[4000]*3)
        b=Battle(actors("drk"),tick_phase=.5)
        cast(b,0,"Abyssal Drain","caster",hits=3)
        cast(b,1,"Abyssal Drain","caster",hits=0)
        b.run(2)
        self.assertEqual([v for _,v,_ in heals(b,target="caster")],[5000]*3)

    def test_next_hit_mitigation_reserved_at_prepare(self):
        b=Battle(actors("sam"),tick_phase=.9)
        cast(b,0,"Tengentsu","caster")
        b.schedule_raid_damage(1,1,"caster",1000)
        b.schedule_raid_damage(1.1,1.1,"caster",1000)
        b.run(2.2)
        received=[e.amount for _,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED]
        self.assertEqual(received,[900,1000])

    def test_dot_refresh_shared_phase_and_cleanse(self):
        b=Battle(actors("whm"),tick_phase=.5)
        b.schedule_dot(0,"target",1000,12,"bleed",dispellable=True)
        b.schedule_dot(2,"target",2000,12,"bleed",dispellable=True)
        cast(b,4,"Esuna")
        b.run(15)
        self.assertEqual([(t,e.amount) for t,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                         [(500,1000),(3500,2000)])

    def test_overlapping_max_hp_recomputed_on_expiry(self):
        a,t,o=actors("war")
        o.job="sch"
        b=Battle((a,t,o),tick_phase=.5)
        cast(b,0,"Thrill of Battle","caster")
        b.schedule_action(5,"other",CATALOG.resolve("sch","Protraction"),"caster")
        b.run(6)
        self.assertEqual(a.max_hp,132000)
        b.run(11)
        self.assertEqual(a.max_hp,110000)
        b.run(16)
        self.assertEqual(a.max_hp,100000)

    def test_followup_consumes_visible_status(self):
        b=Battle(actors("whm"),tick_phase=.5)
        cast(b,1,"Temperance","caster")
        cast(b,2,"Divine Caress","caster")
        b.run(2)
        self.assertNotIn(("divine_grace","caster"),b.actors["caster"].statuses)
        self.assertIn(("divine_caress","caster"),b.actors["target"].statuses)

    def test_seraphism_uses_resolved_action_names(self):
        b=Battle(actors("sch"),tick_phase=.5)
        cast(b,1,"Seraphism","caster")
        cast(b,2,"Manifestation")
        cast(b,3,"Accession")
        b.run(3)
        actions=[e.skill.id for _,e in b.events if e.kind is EventKind.ACTION_RESOLVED]
        self.assertEqual(actions,["sch.seraphism","sch.manifestation","sch.accession"])

    def test_eukrasian_spells_are_explicit_actions(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,1,"Eukrasian Diagnosis")
        cast(b,2,"Diagnosis")
        b.run(2)
        self.assertEqual([x[2] for x in heals(b,target="target")],
                         ["sge.eukrasian_diagnosis","sge.diagnosis"])

    def test_bell_delay_and_fully_absorbed_hit(self):
        b=Battle(actors(),tick_phase=.5)
        cast(b,0,"Liturgy of the Bell","caster")
        cast(b,.1,"Divine Benison","caster")
        b.schedule_damage(1,"caster",4000)
        b.schedule_damage(2,"caster",3000)
        b.run(2)
        self.assertFalse(heals(b,target="other"))
        b.run(2.6)
        self.assertEqual(heals(b,target="other"),[(2600,4000,"whm.liturgy_of_the_bell")])
        self.assertEqual(b.actors["caster"].statuses["bell","caster"].stacks,4)

    def test_skill_specific_delay_survives_release(self):
        b=Battle(actors(),tick_phase=.5)
        spec = replace(CATALOG.resolve("whm","Liturgy of the Bell"),heal_delay_ms=1100)
        b.schedule_action(0,"caster",spec,"caster")
        b.schedule_damage(1,"caster",1000)
        cast(b,1.5,"Close Bell","caster")
        b.run(2)
        self.assertEqual(heals(b,target="other"),[(1500,8000,"whm.liturgy_of_the_bell")])
        b.run(2.1)
        self.assertEqual(heals(b,target="other")[-1],(2100,4000,"whm.liturgy_of_the_bell"))

    def test_dot_bell_proc_waits_for_all_same_tick_damage(self):
        for reverse in (False,True):
            b=Battle(actors(),tick_phase=.5)
            cast(b,0,"Liturgy of the Bell","caster")
            for target in (("other","target","caster") if reverse else ("caster","target","other")):
                b.schedule_dot(0,target,10000,3,"bleed")
            b.run(.5)
            self.assertEqual([a.hp for a in b.actors.values()],[90000]*3)
            b.run(1.1)
            self.assertEqual([a.hp for a in b.actors.values()],[94000]*3)

    def test_next_hit_proc_bound_to_reserved_packet(self):
        b=Battle(actors("sam"),tick_phase=.9)
        cast(b,0,"Tengentsu","caster")
        b.schedule_raid_damage(1,2.5,"caster",1000)
        b.schedule_raid_damage(1.1,.9,"caster",1000)
        b.run(3)
        self.assertFalse(heals(b,target="caster"))
        self.assertFalse(any(s.spec.id=="tengentsus_foresight" for s in b.actors["caster"].statuses.values()))
        b.run(4)
        self.assertEqual([e.amount for _,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                         [1000,900])
        self.assertEqual(heals(b,target="caster"),[(3900,2000,"sam.tengentsu")])

    def test_haima_refreshed_shield_outlives_stack_window(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Haima")
        b.schedule_damage(14,"target",3000)
        b.run(16)
        target=b.actors["target"]
        self.assertEqual(heals(b,target="target"),[(15000,6000,"sge.haima")])
        self.assertEqual(target.statuses["haima","caster"].barrier,3000)
        self.assertNotIn(("haima_stacks",""),target.statuses)
        b.schedule_damage(20,"target",3000)
        b.run(20)
        self.assertEqual(target.hp,target.max_hp)
        self.assertNotIn(("haima","caster"),target.statuses)

    def test_sage_offensive_aliases_share_only_hit_behavior(self):
        gcd=CATALOG.resolve("sge","GCD")
        for name in ("Dosis","Dyskrasia II","Phlegma III","Toxikon II"):
            self.assertIs(CATALOG.resolve("sge",name),gcd)
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Kardia")
        cast(b,1,"Phlegma III","caster",hits=3)
        cast(b,2,"Toxikon II","caster",hits=0)
        b.run(3)
        self.assertEqual(heals(b,target="target"),[(1600,1700,"sge.kardia")])

    def test_physis_and_philosophia_accepted_approximations(self):
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Physis II")
        b.run(13)
        self.assertEqual([v for _,v,_ in heals(b,target="target")],[1430]*5)
        b=Battle(actors("sge"),tick_phase=.5)
        cast(b,0,"Philosophia","caster")
        cast(b,1,"GCD","caster",hits=0)
        b.run(1.6)
        self.assertEqual(heals(b,target="other"),[(1600,1500,"sge.philosophia")])

    def test_default_run_includes_dot_duration(self):
        b=Battle(actors(),tick_phase=.5)
        b.schedule_dot(0,"target",1000,9)
        b.run()
        self.assertEqual([t for t,e in b.events if e.kind is EventKind.DAMAGE_RECEIVED],
                         [500,3500,6500])

    def test_improvisation_early_interrupt_does_not_grant_barrier(self):
        b=Battle(actors("dnc"),tick_phase=.5)
        cast(b,0,"Improvisation","caster",duration=12)
        cast(b,1,"GCD","caster")
        b.run(25)
        self.assertFalse(any(s.spec.id=="improvised_finish" for a in b.actors.values()
                             for s in a.statuses.values()))
        self.assertEqual([t for t,_,_ in heals(b,target="target")],[500,3500,6500,9500,12500])


class PreviewTests(unittest.TestCase):
    def test_all_skills_preview_matches_full(self):
        def hp_event(time,event):
            return (time,event.target.id,event.hp_before,event.hp_after,event.max_hp)

        def state(b):
            return (
                [(a.id,a.hp,a.max_hp,dict(a.links),
                  [(s.uid,s.spec.id,s.source.id,s.expires_at,s.stacks,s.barrier,
                    s.original_barrier,s.stored,s.reserved,s.last_fired,
                    s.source_multiplier,s.target_multiplier,s.critical)
                   for s in a.statuses.values()]) for a in b.actors.values()],
                b.dots,b.diagnostics,b.regen_phases,b.tick_phase,
            )

        for spec in CATALOG.by_id.values():
            with self.subTest(skill=spec.id):
                points = []
                full = Battle(actors(spec.job),seed=42,natural_regen=True)
                preview = Battle(actors(spec.job),seed=42,natural_regen=True,
                                 record_events=False,observe_kinds=(EventKind.HP_CHANGED,),
                                 observer=lambda b,e: points.append(hp_event(b.now,e)))
                for b in (full,preview):
                    cast(b,1,spec.id,duration=6,hits=3)
                    b.schedule_damage(2,None,12000)
                    b.schedule_raid_damage(3,2,None,25000,
                                           dot={"duration":9,"value":2500,"name":"bleed"})
                    b.schedule_damage(8,"caster",24000)
                    b.run(4).run(45)
                self.assertEqual(points,[hp_event(t,e) for t,e in full.events
                                         if e.kind is EventKind.HP_CHANGED])
                self.assertEqual(state(preview),state(full))
                self.assertFalse(preview.events)

    def test_observation_is_independent_of_recording(self):
        event = CombatEvent(EventKind.HP_CHANGED)
        with self.assertRaises(AttributeError):
            event.kind = EventKind.TICK
        for record in (False,True):
            for kinds in (None,(),(EventKind.HP_CHANGED,)):
                with self.subTest(record=record,kinds=kinds):
                    received = []
                    b = Battle(actors(),record_events=record,observe_kinds=kinds,
                               observer=lambda b,e: received.append(e.kind))
                    b.damage("target",1000)
                    expected = [EventKind.DAMAGE_RECEIVED,EventKind.HP_CHANGED]
                    self.assertEqual(received,[k for k in expected if kinds is None or k in kinds])
                    self.assertEqual([e.kind for _,e in b.events],expected if record else [])
                    with self.assertRaisesRegex(ValueError,"in the past"):
                        b.schedule_damage(-1,"target",1000)

if __name__=="__main__":
    unittest.main()
