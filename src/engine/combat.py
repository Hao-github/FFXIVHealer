"""Event-driven HP simulation: actor state, event queue, server ticks and settlement.
All runtime times are integer milliseconds; the input layer converts seconds.
Status effects and reactive combat mechanics are added separately.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush
from itertools import count
from random import Random
from typing import NamedTuple

from src.config import CRIT_MULTIPLIER, PET_COEFFICIENT
from src.skills.dsl.model import EventKind, Linked, SkillSpec, Target


@dataclass(slots=True)
class Actor:
    """Mutable party member: current HP and named links."""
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

    def __post_init__(self):
        self.hp = self.max_hp = self.base_hp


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


class EffectContext:
    """Execute one action's effects with shared targets and uncapped healing results."""
    def __init__(self, battle, source, selected, skill, params):
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.holder = selected
        self.params = params
        self.hit_count = 0
        self.last_heals = {}

    def targets(self, selector):
        """Resolve a relative Target or Linked selector to actors."""
        if selector is Target.PARTY:
            return self.battle.actors
        if selector is Target.SELF:
            actor = self.source
        elif selector is Target.SELECTED:
            actor = self.selected
        elif selector is Target.HOLDER:
            actor = self.holder
        elif isinstance(selector, Linked):
            actor = self.source.links.get(selector.key)
        else:
            raise KeyError(selector)
        return (actor,) if actor else ()

    def execute(self, *effects):
        """Run effects in declaration order within one shared context."""
        for effect in effects:
            effect(self)

    def heal(self, value, actor=None, *, magic=None, tag=None):
        """Resolve potency and fixed HP once, preserving raw healing and its critical outcome."""
        actor = actor or self.holder
        if actor.hp <= 0:
            return 0
        potency, fixed = value(self, actor) if callable(value) else (value, 0)
        critical = False
        if potency:
            if "critical" in self.params:
                critical = bool(self.params["critical"])
            elif self.battle.crit_rate:
                critical = self.battle.crit_rng.random() < self.battle.crit_rate
            potency *= self.source.potency
            if critical:
                potency *= self.source.crit_multiplier
            if self.skill.pet:
                potency *= self.source.pet_coefficient
        raw = max(0, int(potency + fixed))
        self.last_heals[actor.id] = (raw, critical)
        self.battle._restore(actor, raw, source=self.source, skill=self.skill, direct=True)
        return raw


class Battle:
    """Own actors, a millisecond event queue and settlement for one encounter.

    The caller supplies a validated timeline, its start and its end. Actor/skill
    references, times and hit counts have already been resolved by the input layer.
    """
    def __init__(self, actors, *, start=0, seed=None, tick_phase=None, crit_rate=0.0,
                 natural_regen=False, record_events=True, observer=None, observe_kinds=None):
        self.actors = tuple(actors)
        self.now = self._periodic_from = start
        rng = Random(seed)
        phase = rng.randrange(3000)
        self.tick_phase = phase if tick_phase is None else tick_phase
        if not 0 <= self.tick_phase < 3000 or not 0 <= crit_rate <= 1:
            raise ValueError("Invalid tick phase or critical rate")
        # Keep critical rolls independent of the server tick phases.
        self.crit_rate = crit_rate
        self.crit_rng = Random(f"{seed!r}:critical" if seed is not None else None) if crit_rate else None
        # Precompute the independent phase and fixed recovery amount for each actor.
        self.regen_ticks = tuple((a, rng.randrange(3000), a.base_hp // 100)
                                 for a in self.actors) if natural_regen else ()
        self.record_events = record_events
        self.observer = observer
        self.observe_kinds = None if observe_kinds is None else frozenset(observe_kinds)
        self.events: list[tuple[int, CombatEvent]] = []
        self._queue = []
        self._seq = count()
        # Active periodic damage only. The status system will use the same server tick.
        self.dots = {}

    def schedule(self, when, callback, *args, priority=1):
        """Queue a callback at an absolute millisecond time.
        Expiry (0), action/impact (1), server tick (2). Equal priorities keep input order.
        """
        if when < self.now:
            raise ValueError("Cannot schedule an event in the past")
        heappush(self._queue, (when, priority, next(self._seq), callback, args))

    def run(self, until):
        """Process callbacks through the inclusive endpoint; retain phases across segments."""
        if until < self.now:
            raise ValueError("Cannot run backwards")
        start = self._periodic_from
        def periodic(phase, callback, *args):
            first = start + (phase-start) % 3000
            for t in range(first, until+1, 3000):
                self.schedule(t, callback, *args, priority=2)
        periodic(self.tick_phase, self._tick)
        for actor, phase, amount in self.regen_ticks:
            periodic(phase, self._regen, actor, amount)
        while self._queue and self._queue[0][0] <= until:
            self.now, _, _, callback, args = heappop(self._queue)
            callback(*args)
        self._periodic_from = until+1
        self.now = until
        return self

    def cast(self, source, skill, target=None, params=None):
        """Execute a resolved skill; params carry action outcomes, not input validation."""
        params = params or {}
        if source.hp <= 0 or not params.get("success", True):
            return
        target = target or source
        ctx = EffectContext(self, source, target, skill, params)
        ctx.hit_count = params.get("hits", 1) if "attack" in skill.tags else 0
        ctx.execute(*skill.effects)
        self._publish(CombatEvent(EventKind.ACTION_RESOLVED, source, target, skill,
                                  direct=True, cost=skill.cost, hit=bool(ctx.hit_count)))
        for _ in range(ctx.hit_count):
            self._publish(CombatEvent(EventKind.ACTION_HIT, source, skill=skill, direct=True, hit=True))

    def _publish(self, event):
        """Record and/or dispatch an event; neither option controls settlement."""
        if self.record_events:
            self.events.append((self.now, event))
        if self.observer is not None and (self.observe_kinds is None or event.kind in self.observe_kinds):
            self.observer(self, event)

    def _restore(self, target, amount, *, source=None, skill=None, name="", direct=False):
        """Clamp healing to maximum HP while preserving the uncapped recovery amount."""
        if target.hp <= 0 or amount <= 0:
            return
        before = target.hp
        target.hp = min(target.max_hp, before+amount)
        self._publish(CombatEvent(EventKind.HEAL_RESOLVED, source, target, skill, amount,
                                  target.hp-before, direct=direct, name=name,
                                  hp_before=before, hp_after=target.hp, max_hp=target.max_hp))

    def _regen(self, actor, amount):
        """Recover 1% of base HP on this actor's independent three-second phase."""
        if 0 < actor.hp < actor.max_hp:
            self._restore(actor, amount, source=actor, name="naturalHeal")

    def damage(self, target, amount, damage_type="magic", name="Damage", *, delay=None, dot=None):
        """Prepare damage now. None means land immediately; an explicit delay queues impact.

        Target is an Actor or None (party). Optional DoT is (raw amount, duration_ms,
        name, dispellable). Both damage amounts snapshot defense at preparation.
        """
        targets = self.actors if target is None else (target,)
        packet = []
        for actor in targets:
            factor = 1 if damage_type == "dot" else (
                actor.magic_defense if damage_type == "magic" else actor.physical_defense)
            prepared_dot = None
            if dot is not None:
                value, duration, dot_name, dispellable = dot
                prepared_dot = (value*factor, duration, dot_name, dispellable, value)
            packet.append((actor, amount, amount*factor, prepared_dot))
        if delay is None:
            self._impact(packet, damage_type, name)
        else:
            self.schedule(self.now+delay, self._impact, packet, damage_type, name)

    def _impact(self, packet, damage_type, name):
        """Settle every target before dispatching damage events; then attach prepared DoTs."""
        results = []
        for actor, raw, amount, dot in packet:
            if actor.hp <= 0:
                continue
            incoming = max(0, int(amount))
            before = actor.hp
            actor.hp = max(0, before-incoming)
            if not actor.hp:
                for key in tuple(self.dots):
                    if key[0] == actor.id:
                        del self.dots[key]
            results.append(CombatEvent(
                EventKind.DAMAGE_RECEIVED, target=actor, amount=incoming,
                effective=before-actor.hp, damage_type=damage_type, name=name,
                hit=incoming>0, hp_before=before, hp_after=actor.hp,
                max_hp=actor.max_hp, raw_amount=raw, reduced_pct=amount/raw if raw else 1))
        for event in results:
            self._publish(event)
        for actor, _, _, dot in packet:
            if dot is not None and actor.hp > 0:
                self.apply_dot(actor, *dot)

    def apply_dot(self, actor, amount, duration, name="DoT", dispellable=False, raw_amount=None):
        """Register a prepared DoT for server ticks; old expiry cannot remove a refresh."""
        if actor.hp <= 0 or duration <= 0:
            return
        key = (actor.id, name)
        entry = (actor, amount, dispellable, amount if raw_amount is None else raw_amount)
        self.dots[key] = entry

        def expire():
            if self.dots.get(key) is entry:
                del self.dots[key]
                self._publish(CombatEvent(EventKind.EXPIRE, target=actor, name=name))

        self.schedule(self.now+duration, expire, priority=0)
        self._publish(CombatEvent(EventKind.APPLY, target=actor, name=name))

    def cleanse(self, actor):
        """Remove the first dispellable DoT on the actor."""
        for key, (holder, _, dispellable, _) in self.dots.items():
            if holder is actor and dispellable:
                del self.dots[key]
                return True
        return False

    def _tick(self):
        """Only registered periodic effects participate; expiry is handled by the queue."""
        for key, entry in tuple(self.dots.items()):
            if self.dots.get(key) is entry:
                actor, amount, _, raw = entry
                self._impact(((actor, raw, amount, None),), "dot", key[1])
