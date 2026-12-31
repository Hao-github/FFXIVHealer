"""Immutable skill declarations; no dependency on combat state or UI."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from src.engine.combat import EffectContext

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

Selector: TypeAlias = Target | Linked

class Snapshot(Enum):
    LIVE = auto()
    SOURCE = auto()
    BOTH = auto()

class EventKind(Enum):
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

class EndReason(Enum):
    EXPIRED = auto()
    RELEASED = auto()
    CONSUMED = auto()
    REPLACED = auto()
    BROKEN = auto()
    DEATH = auto()

class Field(Enum):
    DAMAGE = auto()
    HEAL = auto()
    EFFECTIVE_HEAL = auto()

@dataclass(frozen=True, slots=True)
class Potency:
    value: float

@dataclass(frozen=True, slots=True)
class FullHP:
    pass

@dataclass(frozen=True, slots=True)
class PerStack:
    potency: float

@dataclass(frozen=True, slots=True)
class HPScaled:
    minimum: float
    maximum: float
    threshold: float

@dataclass(frozen=True, slots=True)
class EventFraction:
    field: Field
    fraction: float

@dataclass(frozen=True, slots=True)
class MaxHPFraction:
    fraction: float
    source: bool = False

@dataclass(frozen=True, slots=True)
class PreviousHealFraction:
    fraction: float
    critical_only: bool = False

@dataclass(frozen=True, slots=True)
class StoredDamage:
    potency: float
    fraction: float

Amount: TypeAlias = (Potency | FullHP | PerStack | HPScaled | EventFraction |
                     MaxHPFraction | PreviousHealFraction | StoredDamage)

@dataclass(frozen=True, slots=True)
class ActionFilter:
    kind: Kind | None = None
    ids: frozenset[str] = frozenset()
    tags: frozenset[str] = frozenset()

@dataclass(frozen=True, slots=True)
class Trigger:
    kind: EventKind
    actor: Target | None = None
    target: Target | None = None
    action: ActionFilter | None = None
    current: bool = False
    direct: bool = False
    hp_threshold: float | None = None
    inclusive: bool = True
    damage_type: str | None = None

class Direction(Enum):
    OUTGOING = auto()
    INCOMING = auto()
    DAMAGE_TAKEN = auto()

@dataclass(frozen=True, slots=True)
class Modifier:
    direction: Direction
    multiplier: float = 1
    action: ActionFilter | None = None
    force_crit: bool = False
    convert_barrier: bool = False
    free_cost: bool = False
    consume: int = 0
    damage_type: str | None = None

@dataclass(frozen=True, slots=True)
class Heal:
    amount: Amount
    target: Selector = Target.SELECTED
    # An explicit override is useful for healing triggered by damage spells.
    magic: bool | None = None
    tag: str | None = None
    snapshot: Snapshot = Snapshot.LIVE
    coefficient: float = 1

@dataclass(frozen=True, slots=True)
class StatusRef:
    id: str | None = None  # None = the currently executing status instance
    target: Selector = Target.HOLDER
    own: bool = True

@dataclass(frozen=True, slots=True)
class ApplyStatus:
    status: StatusSpec
    target: Selector = Target.SELECTED

@dataclass(frozen=True, slots=True)
class RemoveStatus:
    ref: StatusRef

@dataclass(frozen=True, slots=True)
class ReleaseStatus:
    ref: StatusRef

@dataclass(frozen=True, slots=True)
class BindLink:
    key: str
    target: Selector = Target.SELECTED

@dataclass(frozen=True, slots=True)
class RefillBarrier:
    pass

@dataclass(frozen=True, slots=True)
class StoreEvent:
    field: Field

@dataclass(frozen=True, slots=True)
class Custom:
    """Small, skill-local escape hatch; handler uses public EffectContext services."""
    handler: Callable[[EffectContext], None]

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
    modifiers: tuple[Modifier, ...] = ()
    barrier: Amount | None = None
    barrier_group: str | None = None
    snapshot: Snapshot = Snapshot.LIVE
    max_hp_ratio: float = 0
    hp_floor: int = 0
    exclusive_group: str | None = None
    source_independent: bool = False
    coefficient: float = 1
    # A shield consumed by another action must not fire its expiry rule.
    expire_on_break: bool = False
    interval_ms: int | None = None

Effect: TypeAlias = (Heal | ApplyStatus | RemoveStatus | ReleaseStatus |
                     BindLink | RefillBarrier | StoreEvent | Custom)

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
    # Event-only offensive entries do not calculate enemy damage.
    event_only: bool = False
    pet: bool = False
