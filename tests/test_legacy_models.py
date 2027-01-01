"""Characterize the original v2 engine, not a specification of modern game rules."""
import unittest
from unittest.mock import patch

from src.models.Event import Event
from src.models.Jobs.Healer import Scholar, Sage, WhiteMage
from src.models.Jobs.Tank import Warrior
from src.models.Record import Record, RecordQueue
from src.models.Status import (
    DelayHeal, Dot, EventType, HealBonus, Hot, Mtg, Shield, Timer,
)
from src.models.StatusList import StatusList
from src.models.player import Player


def settle(event):
    event = event.target.as_event_target(event.user.as_event_user(event))
    event.target.deal_with_ready_event(event)
    return event


def cast(source, name, target):
    return settle(getattr(source, name)(target=target).eventList[0])


class LegacyModelTests(unittest.TestCase):
    def test_queue_orders_by_time_then_insertion(self):
        queue = RecordQueue()
        first, second, third = Record(), Record(), Record()
        for time, record in [(2, third), (1, first), (1, second)]:
            queue.push(time, record)
        self.assertEqual(queue.next_record_time, 1)
        self.assertIs(queue.pop(), first)
        self.assertIs(queue.pop(), second)
        self.assertIs(queue.pop(), third)
        self.assertTrue(queue.empty())

    def test_healing_coefficient_incoming_bonus_and_hp_cap(self):
        healer, target = WhiteMage(100000, 10), Warrior(100000, 10)
        target.hp = 94000
        target.status_list.append(HealBonus("bonus", 10, 1.2))
        heal = cast(healer, "CureII", target)
        self.assertEqual(heal.value, 9600)
        self.assertEqual(target.hp, 100000)

    def test_critical_adloquium_inherits_spell_bonus(self):
        healer, target = Scholar(100000, 10), Warrior(100000, 10)
        cast(healer, "Dissipation", healer)
        cast(healer, "Recitation", healer)
        heal = cast(healer, "Adloquium", target)
        self.assertEqual(heal.value, 5760)
        self.assertEqual({s.name: s.value for s in target.status_list.shield_list},
                         {"Galvanize": 10368, "Catalyze": 10368})
        self.assertIsNone(healer.has_status("Recitation"))

    def test_multiplicative_mitigation_before_shield(self):
        boss, tank = Player("boss", 0, 0, 0, 0), Warrior(100000, 10)
        tank.status_list.append(Mtg("reduction", 10, .8))
        tank.status_list.append(Shield("barrier", 15, 3000))
        damage = settle(Event(EventType.MagicDmg, "hit", boss, tank, 10000))
        self.assertAlmostEqual(damage.reduced_pct, .48 * .8)
        self.assertEqual(damage.reduced_value, 3000)
        self.assertEqual(tank.hp, 99160)

    def test_party_event_copies_own_status_instances(self):
        healer = WhiteMage(100000, 10)
        original = healer.MedicaII().eventList[0]
        first = original.copy(healer)
        second = original.copy(Warrior(100000, 10))
        first.status_list[0].value = 0
        self.assertEqual(second.status_list[0].value, 150)

    def test_timer_boundary_and_snapshot_tick(self):
        with patch("src.models.Status.random", return_value=0):
            timer = Timer(3)
            hot = Hot("regen", 6, 250).apply_buff(10)
            dot = Dot("bleed", 6, 100).apply_buff(.5)
        self.assertFalse(timer.update(2))
        self.assertTrue(timer.update(1))
        self.assertIsNone(hot.update(2))
        self.assertEqual(hot.update(1).value, 2500)
        self.assertEqual(dot.update(3).value, 50)

    def test_delayed_heal_threshold_and_expiry(self):
        delayed = DelayHeal("Excogitation", 45, 800)
        self.assertIsNone(delayed.update(1, hpPercentage=.5))
        self.assertEqual(delayed.update(1, hpPercentage=.49).value, 800)
        self.assertEqual(delayed.remain_time, 0)
        self.assertEqual(DelayHeal("Excogitation", 45, 800)
                         .update(45, hpPercentage=1).value, 800)

    def test_haima_refill_and_expiry(self):
        sage, tank = Sage(100000, 10), Warrior(100000, 10)
        cast(sage, "Haima", tank)
        shield = tank.status_list.shield_list[0]
        # Exercise the status's own refill logic. Legacy damage settlement
        # leaves the value unchanged when a hit fully consumes a shield.
        shield.value = 0
        shield.update(1)
        self.assertEqual((shield.value, shield.stack), (3000, 4))
        self.assertEqual(shield.update(14).value, 6000)

    def test_legacy_fully_consumed_shield_retains_value_until_update(self):
        sage, tank = Sage(100000, 10), Warrior(100000, 10)
        cast(sage, "Haima", tank)
        shield = tank.status_list.shield_list[0]
        settle(Event(EventType.TrueDamage, "hit", sage, tank, 3000))
        self.assertEqual((tank.hp, shield.remain_time, shield.value), (100000, 0, 3000))

    def test_visible_status_excludes_hidden_state(self):
        statuses = StatusList([Mtg("hidden", 10, .9, display=False)])
        statuses.append(Shield("visible", 15, 3000))
        self.assertEqual(statuses.get_remaining_times(), {"visible": 15})
        statuses.update(1)
        self.assertEqual(statuses.get_remaining_times(), {"visible": 14})

    def test_legacy_reapplication_does_not_replace_existing_instance(self):
        # Known old bug: assigning a local variable does not update the list.
        # This is a characterization, not a requirement for the replacement engine.
        statuses = StatusList([])
        old = Shield("barrier", 10, 100)
        statuses.append(old)
        statuses.append(Shield("barrier", 20, 200))
        self.assertIs(statuses.shield_list[0], old)
