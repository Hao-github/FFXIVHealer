"""Mutable encounter models and immutable event records; no battle orchestration."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import inf
from typing import NamedTuple

from src.config import CRIT_MULTIPLIER, PET_COEFFICIENT, SHIELD_PRIORITY
from src.skills.dsl.model import CastModifier, EventKind, HealingModifier, Mitigation, SkillSpec, StatusSpec


@dataclass(slots=True)
class Actor:
    """Mutable party member: HP, named links, statuses and cached combat attributes."""
    id: str
    job: str
    base_hp: int
    potency: float  # HP recovered per point of healing potency before modifiers.
    physical_defense: float = 1
    magic_defense: float = 1
    crit_multiplier: float = CRIT_MULTIPLIER
    pet_coefficient: float = PET_COEFFICIENT
    hp: int = field(init=False)
    max_hp: int = field(init=False)
    links: dict[str, Actor] = field(default_factory=dict)
    statuses: dict[tuple[str, str | None], StatusInstance] = field(default_factory=dict)

    # Derived from active states, never a second source of truth.
    healing_rates: dict = field(init=False, default_factory=dict)
    damage_factors: dict = field(init=False, default_factory=lambda: {"magic": 1., "physical": 1.})
    conditional_healing: tuple = field(init=False, default=())
    cast_modifiers: tuple = field(init=False, default=())
    next_hit: tuple = field(init=False, default=())
    shields: tuple = field(init=False, default=())
    shield_total: int = field(init=False, default=0)
    hp_floor: int = field(init=False, default=0)
    hot_total: int = field(init=False, default=0)
    dot_total: int = field(init=False, default=0)

    def __post_init__(self):
        self.hp = self.max_hp = self.base_hp

    def refresh(self):
        """Rebuild aggregates on status changes, without inverse multiplication or drift.

        Periodic totals are noncritical snapshot HP per server tick; live/formula
        effects are excluded and evaluated in their own rules.
        """
        healing, damage = {}, {"magic": 1., "physical": 1.}
        conditional, casts, next_hit, shields = [], [], [], []
        self.hot_total = self.dot_total = self.hp_floor = 0
        hp_ratio = 1.
        for inst in self.statuses.values():
            spec = inst.spec
            self.hp_floor = max(self.hp_floor, spec.hp_floor)
            hp_ratio *= 1+spec.max_hp_ratio
            if inst.barrier:
                shields.append(inst)
            if inst.tick_amount is not None:
                tick = int(inst.tick_amount)
                self.hot_total += max(0, tick)
                self.dot_total += max(0, -tick)
            for i, mod in enumerate(spec.modifiers):
                if isinstance(mod, HealingModifier):
                    f = mod.action
                    if mod.consume or f and (f.ids or f.tags):
                        conditional.append((inst, i, mod))
                    else:
                        key = mod.direction, f.kind if f else None
                        healing[key] = healing.get(key, 1.) * mod.multiplier
                elif isinstance(mod, Mitigation):
                    if mod.next_hit:
                        next_hit.append((inst, mod))
                    else:
                        for kind in damage:
                            if mod.damage_type is None or mod.damage_type == kind:
                                damage[kind] *= mod.multiplier
                elif isinstance(mod, CastModifier):
                    casts.append((inst, i, mod))
        self.healing_rates, self.damage_factors = healing, damage
        self.conditional_healing, self.cast_modifiers, self.next_hit = tuple(conditional), tuple(casts), tuple(next_hit)
        self.shields = tuple(sorted(shields, key=lambda s: SHIELD_PRIORITY.get(s.spec.id, inf)))
        self.shield_total = sum(s.barrier for s in shields)
        return int(self.base_hp * hp_ratio)

    def healing_multiplier(self, direction, skill, *, category=None, tag=None, use=None):
        """Read cached common multipliers; inspect only action-specific/consuming effects."""
        kind = category or skill.category
        result = self.healing_rates.get((direction, None), 1.) * self.healing_rates.get((direction, kind), 1.)
        for inst, idx, mod in self.conditional_healing:
            if (mod.direction is direction and (mod.action is None or mod.action.matches(skill, tag, kind))
                    and (not mod.consume or use is not None and use(inst, idx, mod.consume))):
                result *= mod.multiplier
        return result


@dataclass(slots=True)
class StatusInstance:
    """One applied instance; all periodic and nonperiodic states share the same lifetime."""
    uid: int
    key: tuple[str, str | None]
    spec: StatusSpec
    holder: Actor
    source: Actor | None
    skill: SkillSpec | None
    selected: Actor
    applied_at: int
    expires_at: int | None
    critical: bool | None = None
    snapshot_factor: float | None = None
    stacks: int = 0
    last_fired: dict[int, int] = field(default_factory=dict)
    barrier: int = 0
    original_barrier: int = 0
    stored: int = 0
    reserved: int | None = None  # Prepared attack ID for one-hit mitigation.
    tick_amount: float | None = None  # Noncritical snapshot HP, when constant.


class CombatEvent(NamedTuple):
    """Immutable, lightweight record shared by mechanics and observers."""
    kind: EventKind
    actor: Actor | None = None
    target: Actor | None = None
    skill: SkillSpec | None = None
    amount: int | None = None  # Resolved damage or healing before HP clamping.
    effective: int = 0  # Actual HP change (positive damage or healing magnitude).
    direct: bool = False
    damage_type: str | None = None
    name: str = ""
    cost: str | None = None
    hit: bool = False
    hp_before: int | None = None
    hp_after: int | None = None
    max_hp: int = 0
    raw_amount: float | None = None  # Damage before mitigation.
    reduced_pct: float = 1  # Remaining multiplier before shields.
    status_uid: int | None = None
    attack_id: int | None = None
    reduced_value: int = 0  # HP absorbed by barriers.
