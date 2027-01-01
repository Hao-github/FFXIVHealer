"""Immutable definition types for the skill DSL. Runtime state lives in combat.py."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from src.engine.combat import Actor, CombatEvent, EffectContext, StatusInstance

class Kind(str, Enum):
    """Separate spells, weaponskills and abilities for action filters."""
    SPELL = "spell"
    ABILITY = "ability"
    WEAPONSKILL = "weaponskill"

class Target(Enum):
    """Select actors relative to the cast, status or triggering event."""
    SELF = auto()
    SELECTED = auto()
    HOLDER = auto()
    PARTY = auto()
    EVENT_TARGET = auto()

@dataclass(frozen=True, slots=True)
class Linked:
    """Select an actor by a named link stored on the source."""
    key: str

type Selector = Target | Linked

class Snapshot(Enum):
    """Choose live modifiers, source snapshot, or source and target snapshots."""
    LIVE = auto()
    SOURCE = auto()
    BOTH = auto()

class EventKind(Enum):
    """Kinds consumed by the engine, rules and observers."""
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
    """Healing modifier direction relative to the healer or recipient."""
    OUTGOING = auto()
    INCOMING = auto()

# Formulas return (potency, fixed HP). Only potency receives healing modifiers.
# Most skills need a number; rare formulas are ordinary functions.
type Amount = float | Callable[[EffectContext, Actor], tuple[float, float]]
type Effect = Callable[[EffectContext], None]

@dataclass(frozen=True, slots=True)
class ActionFilter:
    """Optional category, stable-ID and semantic-tag restrictions on an action."""
    kind: Kind | None = None
    ids: frozenset[str] = frozenset()
    tags: frozenset[str] = frozenset()

    def matches(self, skill, tag=None, magic=None):
        """Test the action; magic overrides its effective category for healing modifiers."""
        kind = Kind.SPELL if magic is True else Kind.ABILITY if magic is False else skill.category
        return ((self.kind is None or self.kind is kind)
                and (not self.ids or skill.id in self.ids)
                and (not self.tags or self.tags <= (skill.tags | {tag} if tag else skill.tags)))

@dataclass(frozen=True, slots=True)
class Trigger:
    """Match an event kind and optionally a predicate over the status and event."""
    kind: EventKind
    condition: Callable[["StatusInstance", "CombatEvent"], bool] | None = None

@dataclass(frozen=True, slots=True)
class HealingModifier:
    """A healing multiplier, optionally restricted to actions and consuming stacks."""
    direction: Direction
    multiplier: float = 1
    action: ActionFilter | None = None
    consume: int = 0

@dataclass(frozen=True, slots=True)
class Mitigation:
    """Remaining-damage multiplier; next_hit reserves it for one damage packet."""
    multiplier: float
    damage_type: str | None = None
    next_hit: bool = False

@dataclass(frozen=True, slots=True)
class CastModifier:
    """One-cast flags for matching actions, including free cost or barrier conversion."""
    action: ActionFilter
    force_crit: bool = False
    free_cost: bool = False
    convert_barrier: bool = False

@dataclass(frozen=True, slots=True)
class Rule:
    """Run effects on matching triggers, with optional cooldown, stack cost or one-shot gate."""
    triggers: tuple[Trigger, ...]
    effects: tuple[Effect, ...]
    cooldown_ms: int = 0
    consume: int = 0
    once: bool = False

@dataclass(frozen=True, slots=True)
class StatusSpec:
    """Reusable status definition; runtime stacks, expiry, shield HP and snapshots are separate."""
    id: str
    duration_ms: int | None  # None means no scheduled expiry.
    stacks: int = 0
    rules: tuple[Rule, ...] = ()
    modifiers: tuple[HealingModifier | Mitigation | CastModifier, ...] = ()
    barrier: Amount | None = None
    barrier_group: str | None = None  # Competing shields use replacement rules.
    snapshot: Snapshot = Snapshot.LIVE
    snapshot_magic: bool | None = None
    max_hp_ratio: float = 0  # .2 means +20% max HP.
    hp_floor: int = 0  # Minimum HP while taking damage (e.g. invulnerability).
    exclusive_group: str | None = None  # Replace other statuses in this group.
    source_independent: bool = False  # One slot per holder, regardless of source.
    interval_ms: int | None = None  # Cast-relative channel tick spacing.
    display: bool = True  # Include the status in visible report snapshots.

@dataclass(frozen=True, slots=True)
class SkillSpec:
    """Reusable action definition; stable ID, ordered effects, state gates and reaction delay."""
    id: str
    job: str
    name: str
    category: Kind
    effects: tuple[Effect, ...] = ()
    tags: frozenset[str] = frozenset()
    aliases: tuple[str, ...] = ()
    cost: str | None = None  # Evaluation label, not a resource check.
    pet: bool = False
    requires: str | None = None
    forbids: tuple[str, ...] = ()
    transforms: tuple[tuple[str, str | SkillSpec], ...] = ()  # (required status, replacement)
    heal_delay_ms: int = 600  # Triggered direct healing landing delay.
