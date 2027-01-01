"""End-to-end snapshots from the existing fixed-step DataFrame interface."""
import unittest
from unittest.mock import patch

import pandas as pd

from src.Simulation import Simulation


class LegacySimulationTests(unittest.TestCase):
    def simulate(self, raid, healing):
        players = pd.DataFrame([
            dict(name="H1", job="WhiteMage", hp=100000, potency=10),
            dict(name="T1", job="Warrior", hp=100000, potency=10),
        ])
        # Fix random timer phases without changing the old simulator API.
        with patch("src.models.Status.random", return_value=0):
            sim = Simulation(players)
            self.addCleanup(sim.evaluation.output.close)
            sim.add_raid_timeline(pd.DataFrame(raid))
            sim.add_healing_timeline(pd.DataFrame(healing))
            output, _ = sim.run(.25)
        return output.snapshot_list

    def test_damage_single_heal_and_party_heal(self):
        snapshots = self.simulate(
            [dict(prepare_time="00:00", delay=0, target="T1",
                  type="magic", name="raid", damage=20000)],
            [dict(time="00:01", name="Cure", user="H1", target="T1"),
             dict(time="00:02", name="Medica", user="H1", target=None)],
        )
        actual = [(s.time, s.event.name, s.player_info["T1"]["hp"])
                  for s in snapshots if s.event.name in ("raid", "Cure", "Medica")]
        self.assertEqual(actual, [(0, "raid", 90400), (1, "Cure", 95400),
                                  (2, "Medica", 99400)])
        self.assertEqual(snapshots[-1].player_info["H1"]["hp"], 100000)

    def test_legacy_mitigation_is_snapshotted_at_prepare(self):
        snapshots = self.simulate(
            [dict(prepare_time="00:00", delay=2, target="T1",
                  type="magic", name="raid", damage=20000)],
            [dict(time="00:01", name="Rampart", user="T1", target="T1")],
        )
        hit = next(s for s in snapshots if s.event.name == "raid")
        self.assertEqual((hit.time, hit.player_info["T1"]["hp"]), (2, 90400))
        self.assertIn("Rampart", hit.player_info["T1"]["extra"])

    def test_periodic_healing_and_damage(self):
        snapshots = self.simulate(
            [dict(prepare_time="00:00", delay=0, target="T1", type="magic",
                  name="raid", damage=20000,
                  extra_info='{"type":"Dot","name":"bleed","duration":6,"value":1000}'),
             dict(prepare_time="00:07.25", delay=0, target="T1",
                  type="magic", name="end", damage=0)],
            [dict(time="00:01", name="Regen", user="H1", target="T1")],
        )
        # Regen's application also has its name but zero immediate healing.
        hot = [(s.time, s.event.value) for s in snapshots
               if s.event.name == "Regen" and s.event.value > 0]
        dot = [(s.time, s.event.value) for s in snapshots if s.event.name == "bleed"]
        self.assertEqual(hot, [(4, 2500), (7, 2500)])
        self.assertEqual(dot, [(3, 480), (6, 480)])
