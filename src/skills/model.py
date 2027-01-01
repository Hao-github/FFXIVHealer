"""Immutable definitions. Runtime state lives exclusively in the combat engine."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from src.engine.combat import Actor, CombatEvent, EffectContext, StatusInstance

class Kind(str, Enum):
    SPELL = "spell"
    ABILITY = "ability"
    WEAPONSKILL = "weaponskill"

class Target(Enum):
    SELF = auto()
    SELECTED = auto()
    HOLDER = auto()
    PARTY = auto()
    EVENT_TARGET = auto()

@dataclass(frozen=True, slots=True)
class Linked:
    key: str

type Selector = Target | Linked

class Snapshot(Enum):
    LIVE = auto()
    SOURCE = auto()
    BOTH = auto()

class EventKind(Enum):
    # Plain Enum members compare by identity; avoid repeated name hashing in dispatch.
    __hash__ = object.__hash__

    TICK = auto()
    CHANNEL_TICK = auto()
    EXPIRE = auto()
    RELEASE = auto()
    DAMAGE_RECEIVED = auto()
    ACTION_RESOLVED = auto()
    ACTION_HIT = auto()
    HEAL_RESOLVED = auto()
    SHIELD_BROKEN = auto()
    HP_CHANGED = auto()
    APPLY = auto()
    LETHAL = auto()

class Direction(Enum):
    OUTGOING = auto()
    INCOMING = auto()

# Formulas return (potency, fixed HP). Only potency receives healing modifiers.
# Most skills need a number; rare formulas are ordinary functions.
type Amount = float | Callable[[EffectContext, Actor], tuple[float, float]]
type Effect = Callable[[EffectContext], None]

@dataclass(frozen=True, slots=True)
class ActionFilter:
    kind: Kind | None = None
    ids: frozenset[str] = frozenset()
    tags: frozenset[str] = frozenset()

    def matches(self, skill, tag=None, magic=None):
        kind = Kind.SPELL if magic is True else Kind.ABILITY if magic is False else skill.category
        return ((self.kind is None or self.kind is kind)
                and (not self.ids or skill.id in self.ids)
                and (not self.tags or self.tags <= (skill.tags | {tag} if tag else skill.tags)))

@dataclass(frozen=True, slots=True)
class Trigger:
    kind: EventKind
    condition: Callable[["StatusInstance", "CombatEvent"], bool] | None = None

@dataclass(frozen=True, slots=True)
class HealingModifier:
    direction: Direction
    multiplier: float = 1
    action: ActionFilter | None = None
    consume: int = 0

@dataclass(frozen=True, slots=True)
class Mitigation:
    multiplier: float
    damage_type: str | None = None
    next_hit: bool = False

@dataclass(frozen=True, slots=True)
class CastModifier:
    action: ActionFilter
    force_crit: bool = False
    free_cost: bool = False
    convert_barrier: bool = False

@dataclass(frozen=True, slots=True)
class Rule:
    triggers: tuple[Trigger, ...]
    effects: tuple[Effect, ...]
    cooldown_ms: int = 0
    consume: int = 0
    once: bool = False

@dataclass(frozen=True, slots=True)
class StatusSpec:
    id: str
    duration_ms: int | None
    stacks: int = 0
    rules: tuple[Rule, ...] = ()
    modifiers: tuple[HealingModifier | Mitigation | CastModifier, ...] = ()
    barrier: Amount | None = None
    barrier_group: str | None = None
    snapshot: Snapshot = Snapshot.LIVE
    snapshot_magic: bool | None = None
    max_hp_ratio: float = 0
    hp_floor: int = 0
    exclusive_group: str | None = None
    source_independent: bool = False
    interval_ms: int | None = None
    display: bool = True

@dataclass(frozen=True, slots=True)
class SkillSpec:
    id: str
    job: str
    name: str
    category: Kind
    effects: tuple[Effect, ...] = ()
    tags: frozenset[str] = frozenset()
    aliases: tuple[str, ...] = ()
    cost: str | None = None
    pet: bool = False
    requires: str | None = None
    forbids: tuple[str, ...] = ()
    transforms: tuple[tuple[str, str | SkillSpec], ...] = ()
    heal_delay_ms: int = 600
