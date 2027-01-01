"""Test definition-time contracts without importing or replacing the legacy engine."""
import csv
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock

from src.config import (
    CONFIG_DIR, CRIT_MULTIPLIER, DEFAULT_HEAL_DELAY_MS, PET_COEFFICIENT,
    SHIELD_PRIORITY, SHIELD_OVERWRITE_PRIORITY,
)
from src.skills.dsl import ms
from src.skills.dsl.book import SkillBook
from src.skills.dsl.effects import apply, barrier, heal, hot, status
from src.skills.dsl.formulas import previous_heal_fraction
from src.skills.dsl.model import EventKind, Kind, Target
from src.skills.dsl.triggers import action_filter, healed, hp_below, on, received


class DefinitionTests(unittest.TestCase):
    def test_dsl_imports_without_either_engine(self):
        subprocess.run([sys.executable, "-c", """
import sys
from src.skills.dsl import book, effects, formulas, model, triggers
assert not any(name.startswith(('src.engine', 'src.models', 'src.Simulation', 'src.skills.registry'))
               for name in sys.modules)
"""], check=True)

    def test_skill_book_metadata(self):
        book = SkillBook("sch")
        effect = heal(300)
        spec = book.spell("Adloquium", effect, single=True, heal_delay=.85)
        self.assertEqual((spec.id, spec.category, spec.cost, spec.heal_delay_ms),
                         ("sch.adloquium", Kind.SPELL, "gcd", 850))
        self.assertEqual(spec.effects, (effect,))
        self.assertEqual(spec.tags, {"healing_spell", "single_heal_spell"})
        @book.handler("Special Heal", key="special")
        def handler(ctx):
            pass
        self.assertEqual(handler.id, "sch.special")
        self.assertEqual(handler.category, Kind.ABILITY)
        self.assertEqual(str(handler.category), "ability")
        self.assertEqual(book.ability("Earth's Reply").id, "sch.earths_reply")
        with self.assertRaises(ValueError):
            book.ability("")
        with self.assertRaises(ValueError):
            book.ability("Invalid", heal_delay=-1)
        self.assertEqual(handler.heal_delay_ms, DEFAULT_HEAL_DELAY_MS)
        with self.assertRaises(FrozenInstanceError):
            spec.cost = None

    def test_action_filter(self):
        book = SkillBook("sch")
        spec = book.spell("Adloquium", single=True)
        gate = action_filter(kind=Kind.SPELL, ids=(spec.id,), tags=("healing_spell",))
        self.assertTrue(gate.matches(spec))
        self.assertFalse(gate.matches(spec, category=Kind.ABILITY))
        self.assertTrue(action_filter(kind=Kind.WEAPONSKILL).matches(
            book.skill("GCD", Kind.WEAPONSKILL)))

    def test_status_and_rule_units(self):
        rule = on(EventKind.TICK, heal(100), cooldown=.6, consume=1, once=True)
        spec = status("regen", 15, stacks=2, rules=(rule,), snapshot=True)
        self.assertEqual((spec.duration_ms, spec.stacks), (15000, 2))
        self.assertEqual((rule.cooldown_ms, rule.consume, rule.once), (600, 1, True))
        self.assertEqual(rule.triggers[0].kind, EventKind.TICK)
        self.assertIsNone(status("permanent", None).duration_ms)
        self.assertEqual(ms(-.6), -600)

    def test_effect_dispatch_and_hot_definition(self):
        ctx = Mock()
        actor = object()
        ctx.targets.return_value = (actor,)
        heal(300, Target.PARTY)(ctx)
        ctx.targets.assert_called_once_with(Target.PARTY)
        ctx.heal.assert_called_once_with(300, (actor,), category=None, tag=None)
        spec = status("buff", 10)
        apply(spec)(ctx)
        ctx.apply.assert_called_once_with(spec, actor)

        ctx.reset_mock()
        hot("regen", 250, 18)(ctx)
        spec, holder = ctx.apply.call_args.args
        self.assertIs(holder, actor)
        self.assertEqual((spec.id, spec.duration_ms, spec.snapshot),
                         ("regen", 18000, True))
        self.assertEqual(spec.rules[0].triggers[0].kind, EventKind.TICK)
        ctx.status = SimpleNamespace(tick_amount=None, spec=spec, holder=actor)
        spec.rules[0].effects[0](ctx)
        ctx.heal.assert_called_once_with(250, actor)

    def test_damage_trigger(self):
        holder = object()
        inst = SimpleNamespace(holder=holder, reserved=3, uid=1)
        event = SimpleNamespace(target=holder, hit=True, effective=0,
                                attack_id=3, status_uid=1)
        self.assertTrue(received().condition(inst, event))
        self.assertFalse(received(hp_loss=True).condition(inst, event))
        self.assertTrue(received(reserved=True).condition(inst, event))
        self.assertIsNone(on(EventKind.TICK, heal(1)).triggers[0].condition)

    def test_healing_trigger_filters_source_and_holder(self):
        inst = SimpleNamespace(source=object(), holder=object())
        event = SimpleNamespace(actor=inst.source, target=inst.holder, direct=True)
        condition = healed(by_source=True, to_holder=True).condition
        self.assertTrue(condition(inst, event))
        event.actor = object()
        self.assertFalse(condition(inst, event))
        self.assertTrue(healed(to_holder=True).condition(inst, event))
        event.direct = False
        self.assertFalse(healed(to_holder=True).condition(inst, event))
        self.assertTrue(healed(to_holder=True, direct=False).condition(inst, event))

    def test_hp_threshold_uses_settlement_without_duplicate_hp_event(self):
        holder = SimpleNamespace(hp=500, max_hp=1000)
        inst = SimpleNamespace(uid=1, holder=holder)
        rules = {trigger.kind: trigger.condition for trigger in hp_below(.5)}
        event = SimpleNamespace(target=holder, hp_after=500, max_hp=1000,
                                effective=100, status_uid=1)
        self.assertTrue(rules[EventKind.DAMAGE_RECEIVED](inst, event))
        self.assertTrue(rules[EventKind.HEAL_RESOLVED](inst, event))
        self.assertTrue(rules[EventKind.HP_CHANGED](inst, event))
        self.assertTrue(rules[EventKind.APPLY](inst, event))
        event.effective = 0
        self.assertFalse(rules[EventKind.HEAL_RESOLVED](inst, event))
        event.target = object()
        self.assertFalse(rules[EventKind.DAMAGE_RECEIVED](inst, event))
        event.status_uid = 2
        self.assertFalse(rules[EventKind.APPLY](inst, event))

    def test_barrier_uses_previous_heal(self):
        target = SimpleNamespace(id="T1")
        ctx = Mock()
        ctx.targets.return_value = (target,)
        ctx.last_heals = {"T1": (5760, True)}
        formula = previous_heal_fraction(1.8, critical_only=True)
        barrier("catalyze", formula, 30)(ctx)
        spec, holder = ctx.apply.call_args.args
        self.assertIs(holder, target)
        self.assertEqual(spec.barrier(ctx, target), (0, 10368))
        ctx.last_heals["T1"] = (3600, False)
        self.assertEqual(spec.barrier(ctx, target), (0, 0))


class ConfigurationTests(unittest.TestCase):
    def test_default_values_and_table_keys(self):
        self.assertEqual((CRIT_MULTIPLIER, PET_COEFFICIENT, DEFAULT_HEAL_DELAY_MS),
                         (1.6, .95, 600))
        with (CONFIG_DIR / "jobs.csv").open(newline="") as file:
            jobs = list(csv.DictReader(file))
        self.assertEqual(len({j["id"] for j in jobs}), len(jobs))
        scholar = next(j for j in jobs if j["id"] == "sch")
        self.assertEqual((scholar["gcd_potency"], scholar["ether_potency"]),
                         ("295", "100"))
        self.assertEqual(SHIELD_PRIORITY.keys(), SHIELD_OVERWRITE_PRIORITY.keys())
        self.assertLess(SHIELD_PRIORITY["the_blackest_night"],
                        SHIELD_PRIORITY["galvanize"])
        self.assertGreater(SHIELD_OVERWRITE_PRIORITY["eukrasian_diagnosis"],
                           SHIELD_OVERWRITE_PRIORITY["galvanize"])
