"""Event-driven HP simulation: actor state, event queue, server ticks and settlement.
All runtime times are integer milliseconds; the input layer converts seconds.
Own ordinary status lifetime and shared periodic rules; other reactions follow separately.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush
from itertools import count
from math import prod
from random import Random
from typing import NamedTuple

from src.config import CRIT_MULTIPLIER, PET_COEFFICIENT
from src.skills.dsl.model import (Direction, EventKind, HealingModifier, Linked, Rule,
                                  SkillSpec, Snapshot, StatusSpec, Target, Trigger)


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
    statuses: dict[tuple[str, str | None], StatusInstance] = field(default_factory=dict)

    def __post_init__(self):
        self.hp = self.max_hp = self.base_hp


    def healing_multiplier(self, direction, skill, *, magic=None, tag=None):
        """Combine active non-consuming healing modifiers; stack mechanics follow separately."""
        return prod(mod.multiplier for inst in self.statuses.values()
                    for mod in inst.spec.modifiers
                    if isinstance(mod, HealingModifier) and mod.direction is direction
                    and not mod.consume and (mod.action is None or mod.action.matches(skill, tag, magic)))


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
    source_factor: float | None = None
    target_factor: float | None = None
    stacks: int = 0
    last_fired: dict[int, int] = field(default_factory=dict)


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


class EffectContext:
    """Execute one action's effects with shared targets and uncapped healing results."""
    def __init__(self, battle, source, selected, skill, params, status=None):
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.status = status
        self.holder = status.holder if status else selected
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

    def apply(self, spec, actor=None):
        """Bind an ordinary status to the caster and selected target."""
        return self.battle.apply(spec, actor or self.holder, self)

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
            inst = self.status
            source_factor = (inst.source_factor if inst and inst.source_factor is not None
                             else self.source.potency * self.source.healing_multiplier(
                                 Direction.OUTGOING, self.skill, magic=magic, tag=tag))
            target_factor = (inst.target_factor if inst and inst.target_factor is not None
                             else actor.healing_multiplier(Direction.INCOMING, self.skill,
                                                           magic=magic, tag=tag))
            potency *= source_factor * target_factor
            if critical:
                potency *= self.source.crit_multiplier
            if self.skill.pet:
                potency *= self.source.pet_coefficient
        raw = max(0, int(potency + fixed))
        self.last_heals[actor.id] = (raw, critical)
        self.battle.resolve_hp(((actor, raw, None),), source=self.source, skill=self.skill,
                               name=self.status.spec.id if self.status else "", direct=self.status is None)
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
        # Only states subscribed to the shared server tick enter this ordered registry.
        self._ticks = {}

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

    def resolve_hp(self, changes, *, source=None, skill=None, name="", direct=False, damage_type=None):
        """Settle (target, signed HP delta, raw damage or None) before dispatching any event.

        Damage deltas are negative, recovery positive. Keep the damage category even
        for zero damage; event amounts remain positive magnitudes for reporting.
        """
        damage = damage_type is not None
        kind = EventKind.DAMAGE_RECEIVED if damage else EventKind.HEAL_RESOLVED
        results = []
        for actor, delta, raw in changes:
            if actor.hp <= 0 or not damage and delta <= 0:
                continue
            before = actor.hp
            change = int(delta)
            actor.hp = max(0, min(actor.max_hp, before+change))
            if not actor.hp:
                for inst in tuple(actor.statuses.values()):
                    self.remove(inst)
            results.append(CombatEvent(
                kind, source, actor, skill, amount=abs(change),
                effective=abs(actor.hp-before), direct=direct, damage_type=damage_type,
                name=name, hit=damage and change < 0, hp_before=before,
                hp_after=actor.hp, max_hp=actor.max_hp, raw_amount=raw,
                reduced_pct=-delta/raw if damage and raw else 1))
        for event in results:
            self._publish(event)

    def _regen(self, actor, amount):
        """Recover 1% of base HP on this actor's independent three-second phase."""
        if 0 < actor.hp < actor.max_hp:
            self.resolve_hp(((actor, amount, None),), source=actor, name="naturalHeal")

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
                # The packet snapshots damage before landing; the attached effect is an ordinary state.
                def pulse(ctx, raw=value, reduced=value*factor, name=dot_name):
                    ctx.battle._impact(((ctx.holder, raw, reduced, None),), "dot", name)
                prepared_dot = StatusSpec(dot_name, duration,
                    rules=(Rule((Trigger(EventKind.TICK),), (pulse,)),),
                    source_independent=True, dispellable=dispellable, periodic="damage")
            packet.append((actor, amount, amount*factor, prepared_dot))
        if delay is None:
            self._impact(packet, damage_type, name)
        else:
            self.schedule(self.now+delay, self._impact, packet, damage_type, name)

    def _impact(self, packet, damage_type, name):
        """Settle every target before dispatching damage events; then attach prepared DoTs."""
        self.resolve_hp(((actor, -max(0, amount), raw) for actor, raw, amount, _ in packet),
                        damage_type=damage_type, name=name)
        for actor, _, _, dot in packet:
            if dot is not None and actor.hp > 0:
                self.apply(dot, actor)

    def apply(self, spec, holder, ctx=None):
        """Apply or refresh any status, snapshot its coefficients, and register its Tick rules."""
        if holder.hp <= 0 or spec.duration_ms is not None and spec.duration_ms <= 0:
            return
        source = ctx.source if ctx else None
        skill = ctx.skill if ctx else None
        key = (spec.id, source.id if source and not spec.source_independent else None)
        if previous := holder.statuses.get(key):
            self.remove(previous)
        expires = None if spec.duration_ms is None else self.now + spec.duration_ms
        inst = StatusInstance(next(self._seq), key, spec, holder, source, skill,
                              ctx.selected if ctx else holder, self.now, expires,
                              ctx.params.get("critical") if ctx else None, stacks=spec.stacks)
        if source and spec.snapshot is not Snapshot.LIVE:
            inst.source_factor = source.potency * source.healing_multiplier(Direction.OUTGOING, skill)
            if spec.snapshot is Snapshot.BOTH:
                inst.target_factor = holder.healing_multiplier(Direction.INCOMING, skill)
        holder.statuses[key] = inst
        rules = tuple((i, rule) for i, rule in enumerate(spec.rules)
                      if any(t.kind is EventKind.TICK for t in rule.triggers))
        if rules:
            self._ticks[inst.uid] = (inst, rules)
        if expires is not None:
            self.schedule(expires, self.remove, inst, EventKind.EXPIRE, priority=0)
        self._publish(CombatEvent(EventKind.APPLY, source, holder, skill,
                                  name=spec.id, status_uid=inst.uid))
        return inst

    def remove(self, inst, kind=None):
        """Remove one exact instance and its subscription; stale expiry cannot remove a refresh."""
        if inst.holder.statuses.get(inst.key) is not inst:
            return
        if kind is EventKind.EXPIRE:
            self._fire(inst, kind, enumerate(inst.spec.rules))
        if inst.holder.statuses.get(inst.key) is inst:
            del inst.holder.statuses[inst.key]
            self._ticks.pop(inst.uid, None)
        if kind is not None:
            self._publish(CombatEvent(kind, inst.source, inst.holder, inst.skill,
                                      name=inst.spec.id, status_uid=inst.uid))

    def _tick(self):
        """Dispatch only registered Tick rules in application order, including live ground effects."""
        for uid, (inst, rules) in tuple(self._ticks.items()):
            if uid in self._ticks:
                self._fire(inst, EventKind.TICK, rules)

    def _fire(self, inst, kind, rules):
        """Run addressed status rules; global reactions and channel ticks follow separately."""
        event = CombatEvent(kind, inst.source, inst.holder, inst.skill, status_uid=inst.uid)
        params = {} if inst.critical is None else {"critical": inst.critical}
        for i, rule in rules:
            if inst.holder.statuses.get(inst.key) is not inst:
                break
            previous = inst.last_fired.get(i)
            if (inst.stacks < rule.consume or previous is not None and
                    (rule.once or self.now-previous < rule.cooldown_ms)):
                continue
            if not any(t.kind is kind and (t.condition is None or t.condition(inst, event))
                       for t in rule.triggers):
                continue
            inst.stacks -= rule.consume
            if rule.once or rule.cooldown_ms:
                inst.last_fired[i] = self.now
            ctx = EffectContext(self, inst.source, inst.selected, inst.skill, params, inst)
            ctx.execute(*rule.effects)
