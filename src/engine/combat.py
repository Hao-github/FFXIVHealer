"""Event-driven HP simulation: actor state, event queue, server ticks and settlement.
All runtime times are integer milliseconds; the input layer converts seconds.
Aggregate persistent status effects when states change; dispatch only subscribed rules.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from functools import partial, wraps
from heapq import heappop, heappush
from itertools import count
from math import inf
from random import Random
from typing import NamedTuple

from src.config import (CRIT_MULTIPLIER, PET_COEFFICIENT, SHIELD_PRIORITY,
                        SHIELD_OVERWRITE_PRIORITY)
from src.skills.dsl.model import (CastModifier, Direction, EventKind, HealingModifier, Kind, Linked, Mitigation,
                                  SkillSpec, Snapshot, StatusSpec, Target)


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
    hot_total: float = field(init=False, default=0)
    dot_total: float = field(init=False, default=0)

    def __post_init__(self):
        self.hp = self.max_hp = self.base_hp

    def refresh(self):
        """Rebuild aggregates on status changes, without inverse multiplication or drift.

        Periodic totals are noncritical snapshot HP per server tick; live/formula
        effects are excluded and evaluated in their own rules.
        """
        healing, damage = defaultdict(lambda: 1.), {"magic": 1., "physical": 1.}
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
                self.hot_total += max(0, inst.tick_amount)
                self.dot_total += max(0, -inst.tick_amount)
            for i, mod in enumerate(spec.modifiers):
                if isinstance(mod, HealingModifier):
                    f = mod.action
                    if mod.consume or f and (f.ids or f.tags):
                        conditional.append((inst, i, mod))
                    else:
                        healing[mod.direction, f.kind if f else None] *= mod.multiplier
                elif isinstance(mod, Mitigation):
                    if mod.next_hit:
                        next_hit.append((inst, mod))
                    else:
                        for kind in damage:
                            if mod.damage_type is None or mod.damage_type == kind:
                                damage[kind] *= mod.multiplier
                elif isinstance(mod, CastModifier):
                    casts.append((inst, i, mod))
        self.healing_rates, self.damage_factors = dict(healing), damage
        self.conditional_healing, self.cast_modifiers, self.next_hit = tuple(conditional), tuple(casts), tuple(next_hit)
        self.shields = tuple(sorted(shields, key=lambda s: SHIELD_PRIORITY.get(s.spec.id, inf)))
        self.shield_total = sum(s.barrier for s in shields)
        return int(self.base_hp * hp_ratio)

    def healing_multiplier(self, direction, skill, *, magic=None, tag=None, use=None):
        """Read cached common multipliers; inspect only action-specific/consuming effects."""
        kind = Kind.SPELL if magic is True else Kind.ABILITY if magic is False else skill.category
        result = self.healing_rates.get((direction, None), 1.) * self.healing_rates.get((direction, kind), 1.)
        for inst, idx, mod in self.conditional_healing:
            if (mod.direction is direction and (mod.action is None or mod.action.matches(skill, tag, magic))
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
    source_factor: float | None = None
    target_factor: float | None = None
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


class EffectContext:
    """Execute one action's effects with shared targets and uncapped healing results."""
    def __init__(self, battle, source, selected, skill, params, status=None, event=None):
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.status, self.event = status, event
        self.holder = status.holder if status else selected
        self.params = params
        self.hit_count = 0
        self.last_heals = {}
        self._spent = {}
        self._flags = None
        self.cost = skill.cost if skill else None
        self._delay = skill.heal_delay_ms if skill and event and event.kind not in (
            EventKind.TICK, EventKind.CHANNEL_TICK, EventKind.EXPIRE, EventKind.RELEASE) else 0
        self._pending_heals = []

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
            actor = self.source.links.get(selector.key) if self.source else None
        else:
            raise KeyError(selector)
        return (actor,) if actor else ()

    def execute(self, *effects):
        """Run effects in declaration order within one shared context."""
        for effect in effects:
            effect(self)

    def apply(self, spec, actor=None, *, barrier_override=None, duration_override=None):
        """Bind a status to the caster; overrides support copying an existing shield."""
        return self.battle.apply(spec, actor or self.holder, self,
                                 barrier_override=barrier_override, duration_override=duration_override)

    def _use(self, inst, idx, count):
        token = inst.uid, idx
        if token not in self._spent:
            if inst.stacks < count:
                return False
            inst.stacks -= count
            self._spent[token] = inst
        return True

    def cast_modifiers(self):
        """Consume matching cast flags once for all effects and targets."""
        if self.status is not None:
            return ()
        if self._flags is None:
            self._flags = tuple(mod for inst, idx, mod in self.source.cast_modifiers
                                if mod.action.matches(self.skill) and self._use(inst, idx, 1))
            if any(mod.free_cost for mod in self._flags):
                self.cost = None
        return self._flags

    def critical(self):
        """Return a guaranteed/manual outcome, or None for independent random rolls."""
        if any(m.force_crit for m in self.cast_modifiers()):
            return True
        return self.params.get("critical")

    def value(self, value, actor, *, magic=None, tag=None, allow_crit=True):
        """Compute fixed HP and potency-derived HP; only potency receives modifiers."""
        potency, fixed = value(self, actor) if callable(value) else (value, 0)
        critical = False
        if potency:
            inst = self.status
            source_factor = (inst.source_factor if inst and inst.source_factor is not None
                             else self.source.potency * self.source.healing_multiplier(
                                 Direction.OUTGOING, self.skill, magic=magic, tag=tag, use=self._use))
            target_factor = (inst.target_factor if inst and inst.target_factor is not None
                             else actor.healing_multiplier(Direction.INCOMING, self.skill,
                                                           magic=magic, tag=tag, use=self._use))
            potency *= source_factor * target_factor
            if allow_crit:
                critical = self.critical()
                if critical is None:
                    critical = bool(self.battle.crit_rate and self.battle.crit_rng.random() < self.battle.crit_rate)
                if critical:
                    potency *= self.source.crit_multiplier
            if self.skill.pet:
                potency *= self.source.pet_coefficient
        return max(0, int(potency + fixed)), critical

    def heal(self, value, actor=None, *, magic=None, tag=None):
        """Prepare a heal for one actor or a target tuple; return the last raw amount."""
        targets = actor if isinstance(actor, tuple) else (actor or self.holder,)
        changes = []
        raw = 0
        for target in targets:
            if target.hp <= 0:
                continue
            raw, critical = self.value(value, target, magic=magic, tag=tag)
            self.last_heals[target.id] = (raw, critical)
            changes.append((target, raw, None))
        if self._delay:
            self._pending_heals.extend(changes)
        else:
            self.battle.resolve_hp(changes, source=self.source, skill=self.skill,
                                   name=self.status.spec.id if self.status else "", direct=self.status is None)
        return raw

    def finish(self):
        """Schedule prepared reactions and remove exhausted one-cast modifiers."""
        if self._pending_heals:
            self.battle.schedule(self.battle.now+self._delay,
                partial(self.battle.resolve_hp, self._pending_heals, source=self.source,
                        skill=self.skill, name=self.status.spec.id))
        for inst in self._spent.values():
            if inst.stacks == 0:
                self.battle.remove(inst)


def settlement(method):
    """Dispatch reactions after the outermost state-changing operation completes."""
    @wraps(method)
    def run(battle, *args, **kwargs):
        battle._depth += 1
        try:
            result = method(battle, *args, **kwargs)
        finally:
            battle._depth -= 1
        if not battle._depth:
            battle._drain()
        return result
    return run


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
        # Each event kind indexes only its subscribed statuses and rules.
        self.subscriptions = defaultdict(dict)
        self._pending = deque()
        self._draining = False
        self._depth = 0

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
            self._drain()
        self._periodic_from = until+1
        self.now = until
        return self

    @settlement
    def cast(self, source, skill, target=None, params=None):
        """Execute a resolved skill; params carry action outcomes, not input validation."""
        params = params or {}
        if source.hp <= 0 or not params.get("success", True):
            return
        target = target or source
        ctx = EffectContext(self, source, target, skill, params)
        ctx.hit_count = params.get("hits", 1) if "attack" in skill.tags else 0
        ctx.execute(*skill.effects)
        ctx.finish()
        self._publish(CombatEvent(EventKind.ACTION_RESOLVED, source, target, skill,
                                  direct=True, cost=ctx.cost, hit=bool(ctx.hit_count)))
        for _ in range(ctx.hit_count):
            self._publish(CombatEvent(EventKind.ACTION_HIT, source, skill=skill, direct=True, hit=True))


    def _publish(self, event):
        """Record and/or dispatch an event; neither option controls settlement."""
        if event.kind not in (EventKind.TICK, EventKind.CHANNEL_TICK, EventKind.EXPIRE,
                              EventKind.RELEASE, EventKind.SHIELD_BROKEN, EventKind.LETHAL):
            if listeners := self.subscriptions.get(event.kind):
                self._pending.append((event, tuple(listeners.values())))
        if self.record_events:
            self.events.append((self.now, event))
        if self.observer is not None and (self.observe_kinds is None or event.kind in self.observe_kinds):
            self.observer(self, event)

    def _drain(self):
        """Dispatch queued reactions in event order, without recursive listener calls."""
        if self._draining or self._depth:
            return
        self._draining = True
        try:
            while self._pending:
                event, listeners = self._pending.popleft()
                for inst, rules in listeners:
                    self._fire(inst, event, rules)
        finally:
            self._draining = False

    @settlement
    def resolve_hp(self, changes, *, source=None, skill=None, name="", direct=False,
                   damage_type=None, attack_id=None, kind=None):
        """Settle (target, signed HP delta, raw damage or None) as one HP packet.

        Mitigation was snapshotted at preparation, shields and HP floors are live.
        Publish the entire packet before reactions. HP_CHANGED bypasses damage/heal rules.
        """
        damage = damage_type is not None
        kind = kind or (EventKind.DAMAGE_RECEIVED if damage else EventKind.HEAL_RESOLVED)
        results, broken, dead = [], [], []
        emit = (self.record_events or bool(self.subscriptions.get(kind)) or
                damage and bool(self.subscriptions.get(EventKind.LETHAL)) or
                self.observer is not None and (self.observe_kinds is None or kind in self.observe_kinds))
        for actor, delta, raw in changes:
            if actor.hp <= 0 or kind is EventKind.HEAL_RESOLVED and delta <= 0:
                continue
            before = actor.hp
            change = int(delta)
            incoming = remaining = max(0, -change) if damage else 0
            if damage:
                for inst in actor.shields:
                    if not remaining:
                        break
                    if not inst.barrier:
                        continue
                    used = min(inst.barrier, remaining)
                    inst.barrier -= used
                    actor.shield_total -= used
                    remaining -= used
                    if not inst.barrier:
                        broken.append(inst)
                if before <= remaining:
                    event = CombatEvent(EventKind.LETHAL, target=actor, amount=remaining)
                    for inst, rules in tuple(self.subscriptions[EventKind.LETHAL].values()):
                        self._fire(inst, event, rules)
                if not incoming and attack_id is not None:
                    for inst, _ in actor.next_hit:
                        if inst.reserved == attack_id:
                            inst.reserved = None
                change = -remaining
            floor = min(actor.hp, actor.hp_floor) if damage else 0
            actor.hp = max(floor, min(actor.max_hp, actor.hp+change))
            if actor.hp <= 0:
                dead.append(actor)
            if emit:
                results.append(CombatEvent(
                    kind, source, actor, skill, amount=abs(change),
                    effective=abs(actor.hp-before), direct=direct, damage_type=damage_type,
                    name=name, hit=incoming>0, hp_before=before,
                    hp_after=actor.hp, max_hp=actor.max_hp, raw_amount=raw,
                    reduced_pct=-delta/raw if damage and raw else 1,
                    attack_id=attack_id, reduced_value=incoming-remaining))
        for event in results:
            self._publish(event)
        for inst in broken:
            self._address(inst, EventKind.SHIELD_BROKEN)
            if not inst.barrier:
                self.remove(inst)
            else:
                # Refilled shields have changed their remaining HP.
                self._refresh(inst.holder)
        for actor in dead:
            for inst in tuple(actor.statuses.values()):
                self.remove(inst)

    def _regen(self, actor, amount):
        """Recover 1% of base HP on this actor's independent three-second phase."""
        if 0 < actor.hp < actor.max_hp:
            self.resolve_hp(((actor, amount, None),), source=actor, name="naturalHeal")

    def prepare_damage(self, target, amount, damage_type="magic", name="Damage", *, delay=None, statuses=()):
        """Prepare one damage packet with ordered follow-up statuses.

        Each status is a definition or a factory accepting the persistent damage
        factor. One-hit mitigation only applies to the direct packet.
        """
        targets = self.actors if target is None else (target,)
        changes, effects = [], []
        attack_id = None if damage_type == "dot" else next(self._seq)
        for actor in targets:
            if actor.hp <= 0:
                continue
            factor = actor.damage_factors.get(damage_type, 1.)
            factor *= (actor.magic_defense if damage_type == "magic" else
                       actor.physical_defense if damage_type == "physical" else 1)
            direct_factor = factor
            if amount > 0 and attack_id is not None:
                for inst, mod in actor.next_hit:
                    if inst.reserved is None and mod.damage_type in (None, damage_type):
                        inst.reserved = attack_id
                        direct_factor *= mod.multiplier
            changes.append((actor, -max(0, amount*direct_factor), amount))
            for definition in statuses:
                spec = definition(factor) if callable(definition) else definition
                effects.append(partial(self.apply, spec, actor))

        settle = partial(self.resolve_hp, changes, damage_type=damage_type, name=name, attack_id=attack_id)
        def land():
            settle()
            for effect in effects:
                effect()
        callback = land if effects else settle
        if delay is None:
            callback()
        else:
            self.schedule(self.now+delay, callback)

    def _refresh(self, actor):
        """Rebuild status aggregates and settle any resulting max-HP change."""
        new = actor.refresh()
        if new != actor.max_hp:
            delta = max(0, new-actor.max_hp)
            actor.max_hp = new
            self.resolve_hp(((actor, delta, None),), kind=EventKind.HP_CHANGED)

    @settlement
    def apply(self, spec, holder, ctx=None, *, barrier_override=None, duration_override=None):
        """Apply any status, resolve conflicts, snapshot values, and subscribe its rules."""
        duration = spec.duration_ms if duration_override is None else duration_override
        if holder.hp <= 0 or duration is not None and duration <= 0:
            return
        source = ctx.source if ctx else None
        skill = ctx.skill if ctx else None
        key = (spec.id, source.id if source and not spec.source_independent else None)
        value = 0
        replaced = []
        if spec.barrier is not None:
            value = ctx.value(spec.barrier, holder, allow_crit=False)[0] if barrier_override is None else barrier_override
            if not value:
                return
            if ctx and any(m.convert_barrier for m in ctx.cast_modifiers()):
                ctx.heal(lambda c,a: (0, value), holder)
                return
            conflicts = [s for s in holder.shields if s.barrier and (s.spec.id == spec.id
                         or spec.barrier_group and s.spec.barrier_group == spec.barrier_group)]
            rank = SHIELD_OVERWRITE_PRIORITY.get(spec.id, 0)
            if any(s.barrier > value if s.spec.id == spec.id else
                   SHIELD_OVERWRITE_PRIORITY.get(s.spec.id, 0) > rank for s in conflicts):
                return
            replaced.extend(conflicts)
        if spec.exclusive_group:
            for inst in tuple(holder.statuses.values()):
                if inst.spec.exclusive_group == spec.exclusive_group:
                    replaced.append(inst)
        if previous := holder.statuses.get(key):
            replaced.append(previous)
        for inst in replaced:
            self.remove(inst, refresh=False)
        if replaced and spec.snapshot is not Snapshot.LIVE:
            holder.refresh()
        expires = None if duration is None else self.now + duration
        inst = StatusInstance(next(self._seq), key, spec, holder, source, skill,
                              ctx.selected if ctx else holder, self.now, expires,
                              ctx.params.get("critical") if ctx else None, stacks=spec.stacks,
                              barrier=value, original_barrier=value)
        if source and spec.snapshot is not Snapshot.LIVE:
            inst.source_factor = source.potency * source.healing_multiplier(Direction.OUTGOING, skill, use=ctx._use)
            inst.critical = ctx.critical()
            if spec.snapshot is Snapshot.BOTH:
                inst.target_factor = holder.healing_multiplier(Direction.INCOMING, skill, use=ctx._use)
        if spec.tick_value is not None:
            if spec.tick_value <= 0:
                inst.tick_amount = spec.tick_value
            elif inst.source_factor is not None and inst.target_factor is not None:
                inst.tick_amount = spec.tick_value * inst.source_factor * inst.target_factor
                if skill.pet:
                    inst.tick_amount *= source.pet_coefficient
        holder.statuses[key] = inst
        # Index rules by the kinds they actually consume, not by skill names.
        by_kind = defaultdict(list)
        for i, rule in enumerate(spec.rules):
            for kind in dict.fromkeys(t.kind for t in rule.triggers):
                by_kind[kind].append((i, rule))
        for kind, rules in by_kind.items():
            self.subscriptions[kind][inst.uid] = (inst, tuple(rules))
        self._refresh(holder)
        if expires is not None:
            self.schedule(expires, self.remove, inst, EventKind.EXPIRE, priority=0)
        if EventKind.CHANNEL_TICK in by_kind and (expires is None or self.now+3000 <= expires):
            self.schedule(self.now+3000, self._channel_tick, inst, priority=-1)
        self._publish(CombatEvent(EventKind.APPLY, source, holder, skill,
                                  name=spec.id, status_uid=inst.uid,
                                  hp_after=holder.hp, max_hp=holder.max_hp))
        return inst

    @settlement
    def remove(self, inst, kind=None, *, refresh=True):
        """End one exact instance; stale expiry cannot remove a refreshed status."""
        if inst.holder.statuses.get(inst.key) is not inst:
            return
        if kind is not None:
            self._address(inst, kind)
        if inst.holder.statuses.get(inst.key) is inst:
            del inst.holder.statuses[inst.key]
            for rule in inst.spec.rules:
                for trigger in rule.triggers:
                    self.subscriptions[trigger.kind].pop(inst.uid, None)
            if refresh:
                self._refresh(inst.holder)
        if kind is not None:
            self._publish(CombatEvent(kind, inst.source, inst.holder, inst.skill,
                                      name=inst.spec.id, status_uid=inst.uid))

    def _address(self, inst, kind):
        if entry := self.subscriptions[kind].get(inst.uid):
            self._fire(inst, CombatEvent(kind, inst.source, inst.holder, inst.skill,
                                         status_uid=inst.uid), entry[1])

    def _tick(self):
        """Dispatch only registered server Tick rules in application order."""
        for inst, rules in tuple(self.subscriptions[EventKind.TICK].values()):
            self._fire(inst, CombatEvent(EventKind.TICK, inst.source, inst.holder,
                                         inst.skill, status_uid=inst.uid), rules)

    @settlement
    def _channel_tick(self, inst):
        """Channel ticks are relative to application, including their expiry endpoint."""
        self._address(inst, EventKind.CHANNEL_TICK)
        if inst.holder.statuses.get(inst.key) is inst and (
                inst.expires_at is None or self.now+3000 <= inst.expires_at):
            self.schedule(self.now+3000, self._channel_tick, inst, priority=-1)

    @settlement
    def _fire(self, inst, event, rules):
        """Execute addressed or global rules using one shared effect context per rule."""
        if inst.holder.hp <= 0:
            return
        params = {} if inst.critical is None else {"critical": inst.critical}
        for i, rule in rules:
            if inst.holder.statuses.get(inst.key) is not inst:
                break
            previous = inst.last_fired.get(i)
            if (inst.stacks < rule.consume or previous is not None and
                    (rule.once or self.now-previous < rule.cooldown_ms)):
                continue
            if not any(t.kind is event.kind and (t.condition is None or t.condition(inst, event))
                       for t in rule.triggers):
                continue
            inst.stacks -= rule.consume
            if rule.once or rule.cooldown_ms:
                inst.last_fired[i] = self.now
            ctx = EffectContext(self, inst.source, inst.selected, inst.skill, params, inst, event)
            ctx.execute(*rule.effects)
            ctx.finish()
