"""Event-driven party HP simulation. Owns mutable state, subscriptions and settlement.
Internal times are integer milliseconds; public scheduling accepts seconds.
Offensive inputs describe actual hits, not a complete rotation or damage simulator."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from heapq import heappush, heappop
from itertools import count
from math import isfinite, prod
from numbers import Real
from random import Random
from typing import Callable, NamedTuple

from src.skills.model import *
from src.skills.dsl import ms

@dataclass(slots=True)
class Actor:
    """Mutable party member: current HP, active status instances and named links."""
    id: str
    job: str
    base_hp: int
    potency: float  # HP recovered per point of healing potency before modifiers.
    physical_defense: float = 1
    magic_defense: float = 1
    crit_multiplier: float = 1.6
    pet_coefficient: float = 0.95
    hp: int = field(init=False)
    max_hp: int = field(init=False)
    # Keys are (status ID, source ID); source-independent statuses use an empty source.
    statuses: dict[tuple[str, str], StatusInstance] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.base_hp <= 0 or not isfinite(self.potency) or self.potency < 0:
            raise ValueError("HP must be positive and healing coefficient nonnegative")
        self.hp = self.max_hp = self.base_hp

    @property
    def name(self):
        return self.id

    @property
    def alive(self):
        return self.hp > 0

    def modifiers(self, kind):
        """Yield matching modifiers with their owning instance and index for stack consumption."""
        for s in self.statuses.values():
            for i,m in enumerate(s.spec.modifiers):
                if isinstance(m,kind):
                    yield s,i,m

@dataclass(slots=True)
class StatusInstance:
    """Mutable application of a StatusSpec; source, holder and selected actor may differ."""
    uid: int
    spec: StatusSpec
    source: Actor
    holder: Actor
    skill: SkillSpec
    selected: Actor
    expires_at: int | None
    stacks: int
    applied_at: int
    last_fired: dict[int, int] = field(default_factory=dict)  # Rule index -> last trigger time.
    barrier: int = 0  # Remaining absorbable HP.
    original_barrier: int = 0  # Initial shield value, used for refills.
    stored: int = 0  # Mechanic-specific accumulated amount.
    reserved: int | None = None  # Attack ID for a one-hit mitigation.
    source_multiplier: float = 1
    target_multiplier: float = 1
    critical: bool = False

    def event(self, kind, **kwargs):
        """Create an event addressed to this instance's UID."""
        return CombatEvent(kind,self.source,self.holder,self.skill,status_uid=self.uid,**kwargs)

class CombatEvent(NamedTuple):
    """Immutable, lightweight record shared by mechanics and observers."""
    kind: EventKind
    actor: Actor | None = None
    target: Actor | None = None
    skill: SkillSpec | None = None
    amount: int | None = None  # Resolved amount before HP clamping; may be absent on a hit.
    effective: int = 0  # Actual HP change (positive damage or healing magnitude).
    status_uid: int | None = None
    direct: bool = False
    damage_type: str | None = None
    name: str = ""
    cost: str | None = None
    hit: bool = False
    hp_before: int | None = None
    hp_after: int | None = None
    max_hp: int = 0
    attack_id: int | None = None
    raw_amount: float | None = None  # Damage before mitigation.
    reduced_pct: float = 1  # Remaining multiplier before shields.
    reduced_value: int = 0  # HP absorbed by shields.

    @property
    def label(self):
        return self.name or (self.skill.name if self.skill else self.kind.name)

class EffectContext:
    """One action or status rule; local helpers share a cast's modifier uses."""
    def __init__(self, battle, source, selected, skill, *, status=None, event=None, params=None):
        """Bind a cast or rule to its actors, optional status/event and realized action parameters."""
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.status, self.event, self.params = status, event, params or {}
        self.last_heals, self._spent = {}, set()
        self._cast_flags = None
        self._pending_heals = []
        self._delay = skill.heal_delay_ms if event and event.kind not in (
            EventKind.TICK, EventKind.CHANNEL_TICK, EventKind.EXPIRE, EventKind.RELEASE) else 0
        self.cost = skill.cost

    @property
    def holder(self):
        return self.status.holder if self.status else self.selected

    @property
    def now(self):
        return self.battle.now

    @property
    def hit_count(self):
        return len(self.params.get("_hits", ()))

    def targets(self, selector):
        """Resolve a relative Target or Linked selector to actors."""
        if selector is Target.PARTY:
            return tuple(self.battle.actors.values())
        if selector is Target.SELF:
            actor = self.source
        elif selector is Target.SELECTED:
            actor = self.selected
        elif selector is Target.HOLDER:
            actor = self.holder
        elif selector is Target.EVENT_TARGET:
            actor = self.event.target if self.event else None
        elif isinstance(selector, Linked):
            actor = self.battle.actors.get(self.source.links.get(selector.key))
        else:
            raise KeyError(selector)
        return (actor,) if actor else ()

    def statuses(self, id, target=Target.HOLDER, *, own=True):
        """Find matching status instances; own=False allows other casters' statuses."""
        if id is None:
            return (self.status,) if self.status and self.status.uid in self.battle.instances else ()
        return tuple(s for a in self.targets(target) for s in a.statuses.values()
                     if s.spec.id == id and (not own or s.source is self.source or s.spec.source_independent))

    def find(self, id, actor=None, *, own=True):
        """Find a status by ID, normally owned by the source or source-independent."""
        actor = actor or self.holder
        if own:
            return actor.statuses.get((id,self.source.id)) or actor.statuses.get((id,""))
        return next((s for s in actor.statuses.values() if s.spec.id == id), None)

    def execute(self, *effects):
        """Run effects in declaration order within one shared context."""
        for effect in effects:
            effect(self)

    def discard(self, instance):
        """Remove a status without triggering expiry or release rules."""
        self.battle._remove(instance)

    def release(self, instance):
        """Release a status and execute eligible release rules."""
        self.battle._end(instance.uid, EventKind.RELEASE)

    def apply(self, spec, actor=None, *, barrier_override=None):
        """Apply a status to the actor or holder; barrier_override supplies an actual shield value."""
        return self.battle._apply(self, spec, actor or self.holder, barrier_override=barrier_override)

    def heal(self, value, actor=None, *, magic=None, tag=None):
        """Evaluate raw healing, remember its uncapped amount and restore now or on landing."""
        actor = actor or self.holder
        if not actor.alive:
            return 0
        raw, critical = self.value(value, actor, magic=magic, tag=tag)
        self.last_heals[actor.id] = (raw, critical)
        self._restore(actor, raw, direct=self.status is None)
        return raw

    def fixed(self, value, actor=None):
        """Restore fixed HP without potency modifiers."""
        self._restore(actor or self.holder, int(value))

    def _restore(self, actor, raw, *, direct=False):
        # Reserve the reaction now; actual HP recovery happens at its own landing time.
        if raw > 0 and self._delay:
            self._pending_heals.append((actor,raw))
        else:
            self.battle._restore(self, actor, raw, direct=direct)

    def _land_heals(self):
        """Settle all previously reserved heals for this context at their landing time."""
        for actor, raw in self._pending_heals:
            self.battle._restore(self,actor,raw)
        self._pending_heals.clear()

    def diagnostic(self, message):
        self.battle.diagnostics.add(f"{self.skill.id}: {message}")

    def _use(self, inst, idx, count):
        """Consume a modifier's stacks at most once per cast/rule context."""
        token = (inst.uid, idx)
        if token in self._spent:
            return True
        if inst.stacks < count:
            return False
        inst.stacks -= count
        self._spent.add(token)
        return True

    def multiplier(self, actor, direction, *, tag=None, magic=None):
        """Multiply active modifiers in application order, consuming eligible stacks."""
        result = 1.0
        for inst,idx,mod in actor.modifiers(HealingModifier):
            if (mod.direction is direction
                    and (not mod.action or mod.action.matches(self.skill,tag,magic))
                    and (not mod.consume or self._use(inst,idx,mod.consume))):
                result *= mod.multiplier
        return result

    def cast_modifiers(self):
        # Action-dependent flags are independent of healing magic/ability category.
        """Resolve and cache matching one-cast flags so party targets share one use."""
        if self.status is not None:
            return ()
        if self._cast_flags is None:
            self._cast_flags = tuple(mod for inst,idx,mod in self.source.modifiers(CastModifier)
                                     if mod.action.matches(self.skill) and self._use(inst,idx,1))
            if any(mod.free_cost for mod in self._cast_flags):
                self.cost = None
        return self._cast_flags

    def critical(self):
        return any(m.force_crit for m in self.cast_modifiers()) or bool(self.params.get("critical", False))

    def value(self, value, target, *, magic=None, tag=None):
        """Evaluate potency plus fixed HP; snapshot policy and magic govern modifiers."""
        potency, fixed = value(self, target) if callable(value) else (value, 0)
        crit = False
        if potency:
            snap = self.status is not None and self.status.spec.snapshot is not Snapshot.LIVE
            source = self.status.source_multiplier if snap else self.multiplier(
                self.source, Direction.OUTGOING, tag=tag, magic=magic)
            crit = self.status.critical if snap else self.critical()
            incoming = (self.status.target_multiplier if snap and self.status.spec.snapshot is Snapshot.BOTH
                        else self.multiplier(target, Direction.INCOMING, tag=tag, magic=magic))
            potency *= self.source.potency * source * incoming
            if crit:
                potency *= self.source.crit_multiplier
            if self.skill.pet:
                potency *= self.source.pet_coefficient
        return max(0, int(potency+fixed)), crit

    def finish(self):
        """Schedule pending reactions and remove exhausted modifier statuses."""
        if self._pending_heals:
            self.battle._schedule(self.now+self._delay,1,self._land_heals)
        for uid, _ in self._spent:
            inst = self.battle.instances.get(uid)
            if inst and inst.stacks == 0:
                self.battle._remove(inst)

class Battle:
    """Own actors, subscriptions and a deterministic millisecond event heap for one encounter."""
    def __init__(self, actors, *, seed=None, tick_phase=None, observer=None,
                 lifesteal_fractions=None, natural_regen=False,
                 record_events=True, observe_kinds=None):
        """Sample tick phases with seed; observation and log filters never disable mechanics."""
        actors = tuple(actors)
        self.actors = {a.id: a for a in actors}
        if len(self.actors) != len(actors):
            raise ValueError("Duplicate actor ID")
        self.now = 0
        rng = Random(seed)
        phase = rng.randrange(3000)
        self.tick_phase = phase if tick_phase is None else ms(tick_phase)
        if not 0 <= self.tick_phase < 3000:
            raise ValueError("tick_phase must be in [0, 3)")
        self.observer: Callable | None = observer
        self.record_events = record_events
        self.observe_kinds = None if observe_kinds is None else frozenset(observe_kinds)
        # Countdown scheduling must not depend on whether the event log is enabled.
        self._has_emitted = False
        self.events: list[tuple[int, CombatEvent]] = []
        self.diagnostics: set[str] = set()
        self.lifesteal_fractions = dict(lifesteal_fractions or {})
        # One shared HoT/DoT phase, independent life-regeneration phase per actor.
        self.regen_phases = {a.id: rng.randrange(3000) for a in actors} if natural_regen else {}
        self.instances: dict[int, StatusInstance] = {}
        # Dict keys form an ordered set: registrations follow increasing instance IDs.
        self.subscriptions: dict[EventKind, dict[int, None]] = defaultdict(dict)
        # Priority: channel tick (-1), expiry (0), action/impact (1), global tick (2).
        # Sequence numbers make equal-time/equal-priority callbacks deterministic.
        self._queue = []
        self._seq = count()
        self._ids = count(1)
        self._pending = deque()
        self._draining = False
        self._has_run = False
        self.dots = {}
        self._horizon = 0

    def _schedule(self, when, priority, callback, *args):
        """Queue an internal millisecond callback; priority breaks simultaneous-event ties."""
        if when < self.now:
            raise ValueError("Cannot schedule an event in the past")
        heappush(self._queue, (when, priority, next(self._seq), callback, args))

    def _schedule_input(self, time, callback, *args):
        """Convert public seconds and extend the initial clock for countdown inputs."""
        when = ms(time)
        if not self._has_run and not self._has_emitted:
            self.now = min(self.now, when)
        self._schedule(when, 1, callback, *args)

    def schedule_action(self, time, source, skill, target=None, **params):
        """Queue a resolved cast; params describe hits, damage, channel duration and flags."""
        self._schedule_input(time, self.cast, source, skill, target, params)

    def schedule_damage(self, time, target, amount, damage_type="magic", name="Damage"):
        """Queue immediate damage in seconds; target=None selects the party."""
        self._schedule_input(time, self.damage, target, amount, damage_type, name)

    def _mitigated(self, target, amount, damage_type, *, attack_id=None):
        """Evaluate defense and active mitigation; reserve next-hit effects against attack_id."""
        reduced = float(amount)
        if damage_type == "dot":
            return reduced
        reduced *= target.magic_defense if damage_type == "magic" else target.physical_defense
        for inst,_,mod in target.modifiers(Mitigation):
            if mod.damage_type not in (None,damage_type):
                continue
            if mod.next_hit:
                if inst.reserved is not None or attack_id is None or amount <= 0:
                    continue
                inst.reserved = attack_id
            reduced *= mod.multiplier
        return reduced

    def schedule_raid_damage(self, prepare_time, delay, target, amount, damage_type="magic",
                             name="Damage", dot=None):
        """Queue preparation and delayed impact; dot describes an optional per-tick follow-up."""
        if delay < 0:
            raise ValueError("Damage delay cannot be negative")
        self._schedule_input(prepare_time,self._prepare_damage,ms(delay),target,amount,
                       damage_type,name,dot)
        self._horizon = max(self._horizon, ms(prepare_time+delay+(dot["duration"] if dot else 0)))

    def _prepare_damage(self, delay, target_id, amount, damage_type, name, dot):
        """Snapshot each target's mitigation and DoT damage before scheduling impact."""
        targets = self.actors.values() if target_id is None else (self.actors[target_id],)
        packet = []
        attack_id = next(self._ids)
        for target in targets:
            reduced = self._mitigated(target, amount, damage_type, attack_id=attack_id)
            prepared_dot = None if not dot else (
                self._mitigated(target, dot["value"], damage_type),
                dot["duration"], dot.get("name","DoT"), dot.get("dispellable",False), dot["value"])
            packet.append((target,amount,reduced,prepared_dot))
        self._schedule(self.now+delay,1,self._impact,tuple(packet),damage_type,name,attack_id)

    def _impact(self, packet, damage_type, name, attack_id):
        """Apply the whole damage packet, then attach its DoTs to surviving targets."""
        self._damage_batch((p[:3] for p in packet), damage_type, name, attack_id)
        for actor,_,_,dot in packet:
            if dot and actor.alive:
                self._apply_dot(actor.id,dot[0],ms(dot[1]),*dot[2:])

    def schedule_dot(self, time, target, amount, duration, name="DoT", dispellable=False):
        """Queue an already prepared DoT; duration is seconds."""
        self._schedule_input(time,self._apply_dot,target,amount,ms(duration),name,dispellable)
        self._horizon = max(self._horizon, ms(time+duration))

    def _apply_dot(self, target, amount, duration, name, dispellable, raw_amount=None):
        """Refresh the target/name DoT and schedule its millisecond expiration."""
        if not self.actors[target].alive or duration <= 0:
            return
        key = (target,name)
        expires = self.now+duration
        self.dots[key] = (expires, amount, dispellable, amount if raw_amount is None else raw_amount)
        self._schedule(expires,0,self._expire_dot,key,expires)
        self._publish(EventKind.APPLY,target=self.actors[target],name=name)

    def _expire_dot(self, key, expires):
        """Remove only the matching expiry, so old callbacks cannot delete a refreshed DoT."""
        if key in self.dots and self.dots[key][0] == expires:
            del self.dots[key]
            self._publish(EventKind.EXPIRE,target=self.actors[key[0]],name=key[1])

    def cleanse(self, actor):
        """Remove the first dispellable DoT on this actor."""
        for key,(_,_,dispellable,_) in tuple(self.dots.items()):
            if key[0] == actor.id and dispellable:
                del self.dots[key]
                return True
        return False

    def run(self, until=None):
        """Process the heap through until (seconds), retaining phases and pending future events."""
        # Bound periodic work to a scenario's external timeline, unless explicitly extended.
        if until is None and not self._queue and self._horizon <= self.now:
            return self
        end = (max(self._horizon, max((item[0] for item in self._queue), default=self.now))
               if until is None else ms(until))
        if end < self.now:
            raise ValueError("Cannot run backwards")
        start = self.now + self._has_run
        self._has_run = True
        def periodic(phase, callback, *args):
            first = start + (phase-start) % 3000
            for t in range(first, end+1, 3000):
                self._schedule(t, 2, callback, *args)
        periodic(self.tick_phase, self._tick)
        for id, phase in self.regen_phases.items():
            periodic(phase,self._regen,self.actors[id])
        while self._queue and self._queue[0][0] <= end:
            self.now, _, _, callback, args = heappop(self._queue)
            callback(*args)
            self._drain()
        self.now = end
        return self

    def cast(self, source_id, skill, target_id=None, params=None):
        """Resolve state-gated action effects and dispatch one action event plus each landed hit."""
        source = self.actors[source_id]
        target = self.actors[target_id or source_id]
        params = dict(params or {})
        if not source.alive or not params.get("success", True):
            return
        ctx = EffectContext(self,source,target,skill,params=params)
        replacement = next((s for prerequisite,s in skill.transforms
                            if ctx.find(prerequisite,source)),None)
        if replacement:
            skill = replacement
            ctx = EffectContext(self,source,target,skill,params=params)
        if ((skill.requires and not ctx.find(skill.requires,source))
                or any(ctx.find(id,source) for id in skill.forbids)):
            ctx.diagnostic("action prerequisites not met")
            return
        hits = ()
        if "attack" in skill.tags:
            hits = params.get("hits")
            if hits is None:
                hits = (params.get("damage"),)
            elif isinstance(hits, Real):
                if int(hits)!=hits or hits<0:
                    raise ValueError("hits must be a nonnegative integer or list of damage amounts")
                hits = (params.get("damage"),)*int(hits)
            else:
                hits = tuple(hits)
        ctx.params["_hits"] = hits
        ctx.execute(*skill.effects)
        ctx.finish()
        self._publish(EventKind.ACTION_RESOLVED,source,target,skill,
                      direct=True,cost=ctx.cost,hit=bool(hits))
        for hit in hits:
            self._publish(EventKind.ACTION_HIT,source,None,skill,
                          amount=None if hit is None else int(hit),direct=True,hit=True,
                          damage_type=params.get("damage_type",
                              "physical" if skill.category is Kind.WEAPONSKILL else "magic"))
        self._drain()

    def _observes(self, kind):
        return self.observer and (self.observe_kinds is None or kind in self.observe_kinds)

    def _publish(self, kind, *args, **kwargs):
        # Mechanic subscriptions are independent of what is recorded or observed.
        """Construct events only if a mechanic, observer or log consumes them."""
        self._has_emitted = True
        if self.record_events or self.subscriptions.get(kind) or self._observes(kind):
            self._emit(CombatEvent(kind, *args, **kwargs))

    def _emit(self, event):
        """Record/observe an event and queue its current subscribers independently of logging."""
        self._has_emitted = True
        if self.record_events:
            self.events.append((self.now, event))
        if listeners := self.subscriptions.get(event.kind):
            self._pending.append((event,tuple(listeners)))
        if self._observes(event.kind):
            self.observer(self, event)

    def _drain(self):
        """Dispatch queued reactions in order, including follow-up events without recursion."""
        if self._draining or not self._pending:
            return
        self._draining = True
        try:
            # Effects enqueue follow-up events rather than recursively invoking listeners.
            for idx in count():
                if not self._pending:
                    break
                if idx > 10000:
                    raise RuntimeError("Event feedback loop")
                event,listeners = self._pending.popleft()
                for uid in listeners:
                    if inst := self.instances.get(uid):
                        self._fire(inst,event)
        finally:
            self._draining = False

    def _regen(self, actor):
        """Restore 1% of base HP on this actor's independent recovery phase."""
        if actor.alive and actor.hp < actor.max_hp:
            raw = int(actor.base_hp*.01)
            before = actor.hp
            actor.hp = min(actor.max_hp,actor.hp+raw)
            self._publish(EventKind.HEAL_RESOLVED,actor,actor,amount=raw,
                          effective=actor.hp-before,name="naturalHeal")
            self._hp_event(actor,before)

    def _tick(self):
        """Process active DoTs and ordinary status ticks on the shared server phase."""
        for (target,name),(expires,amount,_,raw) in tuple(self.dots.items()):
            if expires > self.now and (target,name) in self.dots:
                self._damage_batch(((self.actors[target],raw,amount),),"dot",name,None)
        for uid in tuple(self.subscriptions[EventKind.TICK]):
            if inst := self.instances.get(uid):
                self._fire(inst,inst.event(EventKind.TICK))

    def _channel_tick(self, uid):
        """Execute a cast-relative tick and schedule the next eligible tick."""
        if inst := self.instances.get(uid):
            self._fire(inst,inst.event(EventKind.CHANNEL_TICK))
            self._schedule_channel_tick(inst)

    def _schedule_channel_tick(self, inst):
        """Queue the next channel tick, including one exactly at its endpoint."""
        interval = inst.spec.interval_ms
        if interval and inst.uid in self.instances and (
                inst.expires_at is None or self.now+interval <= inst.expires_at):
            self._schedule(self.now+interval,-1,self._channel_tick,inst.uid)

    def _fire(self, inst, event):
        """Evaluate matching rules, cooldowns and stack costs before executing effects."""
        if inst.uid not in self.instances or not inst.holder.alive:
            return
        for i, rule in enumerate(inst.spec.rules):
            if inst.uid not in self.instances:
                break
            for trigger in rule.triggers:
                if trigger.kind is event.kind and (trigger.condition is None or trigger.condition(inst,event)):
                    break
            else:
                continue
            previous = inst.last_fired.get(i)
            if inst.stacks < rule.consume or (previous is not None and
                    (rule.once or self.now-previous < rule.cooldown_ms)):
                continue
            inst.stacks -= rule.consume
            inst.last_fired[i] = self.now
            ctx = EffectContext(self, inst.source, inst.selected, inst.skill,
                                status=inst, event=event)
            ctx.execute(*rule.effects)
            ctx.finish()

    def _hp_event(self, actor, before, source=None, skill=None):
        """Capture before/after HP and current maximum HP for threshold rules and observers."""
        self._publish(EventKind.HP_CHANGED,source,actor,skill,
                      hp_before=before,hp_after=actor.hp,max_hp=actor.max_hp)

    def _restore(self, ctx, target, amount, *, direct=False):
        """Cap raw recovery at current maximum HP and publish heal/HP-change events."""
        if not target.alive or amount <= 0:
            return
        before = target.hp
        target.hp = min(target.max_hp,target.hp+amount)
        self._publish(EventKind.HEAL_RESOLVED,ctx.source,target,ctx.skill,
                      amount,target.hp-before,direct=direct,
                      name=ctx.status.spec.id if ctx.status else "",
                      hp_before=before,hp_after=target.hp,max_hp=target.max_hp)
        if target.hp != before:
            self._hp_event(target,before,ctx.source,ctx.skill)

    def _key(self, spec, source):
        return spec.id, "" if spec.source_independent else source.id

    def _apply(self, ctx, spec, target, *, barrier_override=None, duration_override=None):
        """Resolve shield conflicts, create a status instance, snapshot modifiers and subscribe rules."""
        if not target.alive:
            return
        key = self._key(spec,ctx.source)
        value = 0
        if spec.barrier is not None:
            value = ctx.value(spec.barrier,target)[0] if barrier_override is None else barrier_override
            if not value:
                return
            if any(m.convert_barrier for m in ctx.cast_modifiers()):
                ctx.fixed(value,target)
                return
            conflicts = [s for s in target.statuses.values() if s.barrier and (
                s.spec.barrier_group and s.spec.barrier_group == spec.barrier_group
                or self._key(s.spec,s.source) == key)]
            if any(s.barrier > value for s in conflicts):
                return
            for inst in conflicts:
                self._remove(inst)
        if spec.exclusive_group:
            for other in tuple(target.statuses.values()):
                if other.spec.exclusive_group == spec.exclusive_group:
                    self._remove(other)
        if old := target.statuses.get(key):
            self._remove(old)
        duration = spec.duration_ms if duration_override is None else duration_override
        expires = None if duration is None else self.now+duration
        inst = StatusInstance(next(self._ids),spec,ctx.source,target,ctx.skill,
                              ctx.selected,expires,spec.stacks,self.now,
                              barrier=value,original_barrier=value)
        target.statuses[key] = inst
        self.instances[inst.uid] = inst
        if spec.snapshot is not Snapshot.LIVE:
            inst.source_multiplier = ctx.multiplier(ctx.source,Direction.OUTGOING,magic=spec.snapshot_magic)
            inst.critical = ctx.critical()
            if spec.snapshot is Snapshot.BOTH:
                inst.target_multiplier = ctx.multiplier(target,Direction.INCOMING,magic=spec.snapshot_magic)
        if spec.max_hp_ratio:
            self._refresh_max_hp(target)
        for listeners in self._subscriptions(inst):
            listeners[inst.uid] = None
        if expires is not None:
            self._schedule(expires,0,self._end,inst.uid)
        self._schedule_channel_tick(inst)
        self._publish(EventKind.APPLY,inst.source,inst.holder,inst.skill,
                      status_uid=inst.uid,name=spec.id,hp_after=target.hp,max_hp=target.max_hp)
        return inst

    def _refresh_max_hp(self, target):
        """Recompute max HP from base HP and active ratios; adjust current HP accordingly."""
        before = target.hp
        new = int(target.base_hp*prod(1+s.spec.max_hp_ratio for s in target.statuses.values()))
        target.hp = min(new,target.hp+max(0,new-target.max_hp))
        target.max_hp = new
        self._hp_event(target,before)

    def copy_barrier(self, ctx, instance, target, remaining):
        """Apply a shield's remaining value with the supplied lifetime in seconds."""
        if instance.barrier > 0 and remaining > 0:
            return self._apply(ctx,instance.spec,target,barrier_override=instance.barrier,
                               duration_override=ms(remaining))

    def set_hp(self, actor, hp):
        """Clamp HP to legal bounds and notify HP-change rules."""
        before = actor.hp
        actor.hp = min(actor.max_hp,max(0,int(hp)))
        self._hp_event(actor,before)

    def knock_out(self, actor):
        """Set HP to zero and remove active statuses and DoTs."""
        self.set_hp(actor,0)
        self._clear_dead(actor)

    def _clear_dead(self, actor):
        """Remove statuses and DoTs from a knocked-out actor."""
        for inst in tuple(actor.statuses.values()):
            self._remove(inst)
        for key in tuple(self.dots):
            if key[0] == actor.id:
                del self.dots[key]

    def _end(self, uid, kind=EventKind.EXPIRE):
        """Execute eligible expiry/release rules, then remove the instance."""
        if inst := self.instances.get(uid):
            if inst.uid in self.subscriptions[kind]:
                self._fire(inst,inst.event(kind))
            self._remove(inst)
            self._publish(kind,inst.source,inst.holder,inst.skill,name=inst.spec.id)

    def _subscriptions(self, inst):
        """Yield the event subscription buckets required by a status instance."""
        return (self.subscriptions[t.kind] for r in inst.spec.rules for t in r.triggers)

    def _remove(self, inst):
        """Unregister an instance without executing its expiry/release effects."""
        if self.instances.pop(inst.uid,None) is None:
            return
        inst.holder.statuses.pop(self._key(inst.spec,inst.source),None)
        for listeners in self._subscriptions(inst):
            listeners.pop(inst.uid,None)
        if inst.spec.max_hp_ratio:
            self._refresh_max_hp(inst.holder)

    def damage(self, target_id, amount, damage_type="magic", name="Damage"):
        """Compute and settle an immediate single-target or party damage packet."""
        targets = self.actors.values() if target_id is None else (self.actors[target_id],)
        attack_id = None if damage_type == "dot" else next(self._ids)
        packet = [(a,amount,self._mitigated(a,amount,damage_type,attack_id=attack_id))
                  for a in targets if a.alive]
        self._damage_batch(packet,damage_type,name,attack_id)

    def _damage_batch(self, packet, damage_type, name, attack_id):
        # Apply the entire attack before dispatching any reactive party heals.
        """Consume shields and update all targets before dispatching damage-triggered recovery."""
        results, broken = [], []
        for target, raw, amount in packet:
            if not target.alive:
                continue
            incoming = remaining = max(0,int(amount))
            # Status dict insertion order is shield application order.
            for inst in target.statuses.values():
                if not remaining:
                    break
                if not inst.barrier:
                    continue
                used = min(inst.barrier,remaining)
                inst.barrier -= used
                remaining -= used
                if inst.barrier == 0:
                    broken.append(inst)
            if target.hp-remaining <= 0:
                for uid in tuple(self.subscriptions[EventKind.LETHAL]):
                    if inst := self.instances.get(uid):
                        self._fire(inst,CombatEvent(EventKind.LETHAL,target=target,amount=remaining))
            floor = max((s.spec.hp_floor for s in target.statuses.values()),default=0)
            before = target.hp
            target.hp = max(floor,target.hp-remaining)
            event = CombatEvent(EventKind.DAMAGE_RECEIVED,target=target,amount=remaining,
                                effective=before-target.hp,damage_type=damage_type,name=name,
                                hit=incoming>0,hp_before=before,
                                hp_after=target.hp,max_hp=target.max_hp,attack_id=attack_id,
                                raw_amount=raw,reduced_pct=amount/raw if raw else 1,
                                reduced_value=incoming-remaining)
            if not incoming and attack_id is not None:
                for inst in target.statuses.values():
                    if inst.reserved == attack_id:
                        inst.reserved = None
            results.append(event)
        # Capture HP at impact, not at the time a delayed listener runs.
        for event in results:
            self._emit(event)
            self._publish(EventKind.HP_CHANGED,target=event.target,
                          hp_before=event.hp_before,hp_after=event.hp_after,max_hp=event.max_hp)
        for inst in broken:
            self._fire(inst,inst.event(EventKind.SHIELD_BROKEN))
            if not inst.barrier:
                self._remove(inst)
        for event in results:
            if not event.target.alive:
                self._clear_dead(event.target)
        self._drain()
