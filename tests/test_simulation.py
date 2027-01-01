"""Integration regressions for the legacy DataFrame adapter and report snapshots."""
import unittest

import pandas as pd

from src.Simulation import Simulation
from src.skills import CATALOG
from src.engine.combat import EventKind

class SimulationTests(unittest.TestCase):
    def test_legacy_dataframes_use_catalog(self):
        players = pd.DataFrame([
            dict(name="H1",job="WhiteMage",hp=100000,potency=10),
            dict(name="T1",job="Warrior",hp=100000,potency=10),
        ])
        healing = pd.DataFrame([
            dict(time="00:00.000",name="CureII",user="H1",target="T1"),
            dict(time="00:01.000",name="war.rampart",user="T1",target=None),
        ])
        raid = pd.DataFrame([
            dict(prepare_time="00:02.000",name="raid",target="T1",delay=1,
                 type="physics",damage=10000,extra_info='{"type":"Dot","name":"bleed","duration":6,"value":1000}')
        ])
        sim=Simulation(players,tick_phase=.5).add_healing_timeline(healing).add_raid_timeline(raid)
        output,evaluation=sim.run(.01)
        self.assertTrue(output.snapshot_list)
        self.assertEqual(evaluation.cooperation,1)
        self.assertEqual([event.skill.id for _,event in sim.battle.events
                          if event.kind is EventKind.ACTION_RESOLVED],["whm.cure_ii","war.rampart"])
        self.assertEqual([time for time,e in sim.battle.events if
                          e.kind is EventKind.DAMAGE_RECEIVED and e.name=="bleed"],[3500,6500])

    def test_countdown_and_dot_report(self):
        players=pd.DataFrame([dict(name="H1",job="WhiteMage",hp=100000,potency=10)])
        sim=Simulation(players,seed=1,tick_phase=.5)
        sim.add_raid_timeline(pd.DataFrame([dict(prepare_time="00:00.000",name="raid",
            target="H1",damage=1000,extra_info={"type":"Dot","name":"bleed","duration":3,"value":10})]))
        sim.add_healing_timeline(pd.DataFrame([dict(time="-00:05.000",name="Asylum",user="H1")]))
        output,_=sim.run()
        self.assertEqual(output.snapshot_list[0].time,-5)
        self.assertTrue(any("bleed" in s.player_info["H1"]["extra"] for s in output.snapshot_list))
        self.assertNotIn("bleed",output.snapshot_list[-1].player_info["H1"]["extra"])

    def test_simulation_forwards_critical_rate(self):
        players=pd.DataFrame([dict(name="H1",job="WhiteMage",hp=100000,potency=10)])
        healing=pd.DataFrame([dict(time=0,name="Cure",user="H1")])
        sim=Simulation(players,seed=1,crit_rate=1).add_healing_timeline(healing)
        sim.run()
        self.assertEqual([e.amount for _,e in sim.battle.events
                          if e.kind is EventKind.HEAL_RESOLVED],[8000])

    def test_unknown_skill_is_explicit(self):
        sim=Simulation(pd.DataFrame([dict(name="H1",job="WhiteMage",hp=1000,potency=1)]))
        with self.assertRaisesRegex(ValueError,"Unknown skill"):
            sim.add_healing_timeline(pd.DataFrame([dict(time=0,name="not-a-skill",user="H1")]))

if __name__=="__main__":
    unittest.main()
