"""Deterministic event-driven HP simulation for the skill DSL.

Time is measured in integer milliseconds; public scheduling uses seconds.
An attack timeline supplies successful hits and optionally actual outgoing
damage. This is not a DPS rotation, positional, or resource simulator.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from heapq import heappush, heappop
from itertools import count
from math import isfinite, prod
from numbers import Real
from random import Random
from typing import Callable

from src.skills.model import *
from src.skills.dsl import ms

@dataclass(slots=True)
class Actor:
    id: str
    job: str
    base_hp: int
    potency: float
    physical_defense: float = 1
    magic_defense: float = 1
    crit_multiplier: float = 1.6
    pet_coefficient: float = 0.95
    hp: int = field(init=False)
    max_hp: int = field(init=False)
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

@dataclass(slots=True)
class StatusInstance:
    uid: int
    spec: StatusSpec
    source: Actor
    holder: Actor
    skill: SkillSpec
    selected: Actor
    expires_at: int | None
    stacks: int
    applied_at: int
    last_fired: dict[int, int] = field(default_factory=dict)
    barrier: int = 0
    original_barrier: int = 0
    stored: int = 0
    reserved: int | None = None
    source_multiplier: float = 1
    target_multiplier: float = 1
    critical: bool = False

@dataclass(frozen=True, slots=True)
class CombatEvent:
    kind: EventKind
    actor: Actor | None = None
    target: Actor | None = None
    skill: SkillSpec | None = None
    amount: int | None = None
    effective: int = 0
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

    @property
    def label(self):
        return self.name or (self.skill.name if self.skill else self.kind.name)

class EffectContext:
    """One action or status rule; local helpers share a cast's modifier uses."""
    def __init__(self, battle, source, selected, skill, *, status=None, event=None, params=None):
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
        if selector is Target.PARTY:
            return tuple(self.battle.actors.values())
        if isinstance(selector, Linked):
            actor = self.battle.actors.get(self.source.links.get(selector.key))
        else:
            actor = {Target.SELF: self.source, Target.SELECTED: self.selected,
                     Target.HOLDER: self.holder,
                     Target.EVENT_TARGET: self.event.target if self.event else None}[selector]
        return (actor,) if actor else ()

    def statuses(self, id, target=Target.HOLDER, *, own=True):
        if id is None:
            return (self.status,) if self.status and self.status.uid in self.battle.instances else ()
        return tuple(s for a in self.targets(target) for s in a.statuses.values()
                     if s.spec.id == id and (not own or s.source is self.source or s.spec.source_independent))

    def find(self, id, actor=None, *, own=True):
        actor = actor or self.holder
        if own:
            return actor.statuses.get((id,self.source.id)) or actor.statuses.get((id,""))
        return next((s for s in actor.statuses.values() if s.spec.id == id), None)

    def execute(self, *effects):
        for effect in effects:
            effect(self)

    def discard(self, instance):
        self.battle._remove(instance)

    def release(self, instance):
        self.battle._end(instance.uid, EventKind.RELEASE)

    def apply(self, spec, actor=None, *, barrier_override=None):
        return self.battle._apply(self, spec, actor or self.holder, barrier_override=barrier_override)

    def heal(self, value, actor=None, *, magic=None, tag=None):
        actor = actor or self.holder
        if not actor.alive:
            return 0
        raw, critical = self.value(value, actor, magic=magic, tag=tag)
        self.last_heals[actor.id] = (raw, critical)
        self._restore(actor, raw, direct=self.status is None)
        return raw

    def fixed(self, value, actor=None):
        self._restore(actor or self.holder, int(value))

    def _restore(self, actor, raw, *, direct=False):
        # Reserve the reaction now; actual HP recovery happens at its own landing time.
        if raw > 0 and self._delay:
            self._pending_heals.append((actor,raw))
        else:
            self.battle._restore(self, actor, raw, direct=direct)

    def _land_heals(self):
        for actor, raw in self._pending_heals:
            self.battle._restore(self,actor,raw)
        self._pending_heals.clear()

    def diagnostic(self, message):
        self.battle.diagnostics.add(f"{self.skill.id}: {message}")

    def _use(self, inst, idx, count):
        token = (inst.uid, idx)
        if token in self._spent:
            return True
        if inst.stacks < count:
            return False
        inst.stacks -= count
        self._spent.add(token)
        return True

    def multiplier(self, actor, direction, *, tag=None, magic=None):
        result = 1.0
        for inst in actor.statuses.values():
            for idx, mod in enumerate(inst.spec.modifiers):
                if not isinstance(mod, HealingModifier) or mod.direction is not direction:
                    continue
                if mod.action and not mod.action.matches(self.skill, tag, magic):
                    continue
                if not mod.consume or self._use(inst, idx, mod.consume):
                    result *= mod.multiplier
        return result

    def cast_modifiers(self):
        # Action-dependent flags are independent of healing magic/ability category.
        if self.status is not None:
            return ()
        if self._cast_flags is None:
            flags = []
            for inst in tuple(self.source.statuses.values()):
                for idx, mod in enumerate(inst.spec.modifiers):
                    if isinstance(mod, CastModifier) and mod.action.matches(self.skill):
                        if self._use(inst, idx, 1):
                            flags.append(mod)
                            if mod.free_cost:
                                self.cost = None
            self._cast_flags = tuple(flags)
        return self._cast_flags

    def critical(self):
        return any(m.force_crit for m in self.cast_modifiers()) or bool(self.params.get("critical", False))

    def value(self, value, target, *, magic=None, tag=None):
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
        if self._pending_heals:
            self.battle._schedule(self.now+self._delay,1,self._land_heals)
        for uid, _ in self._spent:
            inst = self.battle.instances.get(uid)
            if inst and inst.stacks == 0:
                self.battle._remove(inst)

class Battle:
    def __init__(self, actors, *, seed=None, tick_phase=None, observer=None, lifesteal_fractions=None, natural_regen=False):
        actors = tuple(actors)
        self.actors = {a.id: a for a in actors}
        if len(self.actors) != len(actors):
            raise ValueError("Duplicate actor ID")
        self.now = 0
        self.tick_phase = Random(seed).randrange(3000) if tick_phase is None else ms(tick_phase)
        if not 0 <= self.tick_phase < 3000:
            raise ValueError("tick_phase must be in [0, 3)")
        self.observer: Callable | None = observer
        self.events: list[tuple[int, CombatEvent]] = []
        self.diagnostics: set[str] = set()
        self.lifesteal_fractions = dict(lifesteal_fractions or {})
        self.natural_regen = natural_regen
        self.instances: dict[int, StatusInstance] = {}
        self.subscriptions: dict[EventKind, set[int]] = defaultdict(set)
        self._queue = []
        self._seq = count()
        self._ids = count(1)
        self._pending = []
        self._draining = False
        self._last_tick = None
        self.dots = {}
        self._horizon = 0

    def _schedule(self, when, priority, callback, *args):
        if when < self.now:
            raise ValueError("Cannot schedule an event in the past")
        heappush(self._queue, (when, priority, next(self._seq), callback, args))

    def schedule_action(self, time, source, skill, target=None, **params):
        self._schedule(ms(time), 1, self.cast, source, skill, target, params)

    def schedule_damage(self, time, target, amount, damage_type="magic", name="Damage"):
        self._schedule(ms(time), 1, self.damage, target, amount, damage_type, name)

    def _mitigated(self, target, amount, damage_type, *, attack_id=None):
        reduced = float(amount)
        if damage_type == "dot":
            return reduced
        reduced *= target.magic_defense if damage_type == "magic" else target.physical_defense
        for inst in target.statuses.values():
            for mod in inst.spec.modifiers:
                if not isinstance(mod, Mitigation) or mod.damage_type not in (None, damage_type):
                    continue
                if mod.next_hit and (inst.reserved is not None or attack_id is None or amount <= 0):
                    continue
                reduced *= mod.multiplier
                if mod.next_hit:
                    inst.reserved = attack_id
        return reduced

    def schedule_raid_damage(self, prepare_time, delay, target, amount, damage_type="magic",
                             name="Damage", dot=None):
        if delay < 0:
            raise ValueError("Damage delay cannot be negative")
        self._schedule(ms(prepare_time),1,self._prepare_damage,ms(delay),target,amount,
                       damage_type,name,dot)
        self._horizon = max(self._horizon, ms(prepare_time+delay+(dot["duration"] if dot else 0)))

    def _prepare_damage(self, delay, target_id, amount, damage_type, name, dot):
        targets = self.actors.values() if target_id is None else (self.actors[target_id],)
        packet = []
        attack_id = next(self._ids)
        for target in targets:
            reduced = self._mitigated(target, amount, damage_type, attack_id=attack_id)
            prepared_dot = None if not dot else (
                self._mitigated(target, dot["value"], damage_type),
                dot["duration"], dot.get("name","DoT"), dot.get("dispellable",False))
            packet.append((target,reduced,prepared_dot))
        self._schedule(self.now+delay,1,self._impact,tuple(packet),damage_type,name,attack_id)

    def _impact(self, packet, damage_type, name, attack_id):
        self._damage_batch(((a,amount) for a,amount,_ in packet), damage_type, name, attack_id)
        for actor,_,dot in packet:
            if dot and actor.alive:
                self._apply_dot(actor.id,dot[0],ms(dot[1]),dot[2],dot[3])

    def schedule_dot(self, time, target, amount, duration, name="DoT", dispellable=False):
        self._schedule(ms(time),1,self._apply_dot,target,amount,ms(duration),name,dispellable)
        self._horizon = max(self._horizon, ms(time+duration))

    def _apply_dot(self, target, amount, duration, name, dispellable):
        if not self.actors[target].alive or duration <= 0:
            return
        key = (target,name)
        expires = self.now+duration
        self.dots[key] = (expires, amount, dispellable)
        self._schedule(expires,0,self._expire_dot,key,expires)

    def _expire_dot(self, key, expires):
        if key in self.dots and self.dots[key][0] == expires:
            del self.dots[key]

    def cleanse(self, actor):
        for key,(_,_,dispellable) in tuple(self.dots.items()):
            if key[0] == actor.id and dispellable:
                del self.dots[key]
                return True
        return False

    def run(self, until=None):
        # Bound periodic work to a scenario's external timeline, unless explicitly extended.
        if until is not None and ms(until)<self.now:
            raise ValueError("Cannot run backwards")
        if until is None:
            if not self._queue and self._horizon <= self.now:
                return self
            end = max(self._horizon, max((item[0] for item in self._queue), default=self.now))
        else:
            end = ms(until)
        start = self.now
        phase = self.tick_phase
        first = phase + ((start - phase + 2999) // 3000) * 3000
        if self._last_tick is not None:
            first = max(first, self._last_tick + 3000)
        for t in range(first, end + 1, 3000):
            self._schedule(t, 2, self._tick)
        while self._queue and self._queue[0][0] <= end:
            self.now, _, _, callback, args = heappop(self._queue)
            callback(*args)
            self._drain()
        self.now = end
        return self

    def cast(self, source_id, skill, target_id=None, params=None):
        source = self.actors[source_id]
        target = self.actors[target_id or source_id]
        params = dict(params or {})
        if not source.alive or not params.get("success", True):
            return
        ctx = EffectContext(self,source,target,skill,params=params)
        for prerequisite,replacement in skill.transforms:
            if ctx.find(prerequisite,source):
                skill = replacement
                ctx = EffectContext(self,source,target,skill,params=params)
                break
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
        self._emit(CombatEvent(EventKind.ACTION_RESOLVED,source,target,skill,
                               direct=True,cost=ctx.cost,hit=bool(hits)))
        for hit in hits:
            self._emit(CombatEvent(EventKind.ACTION_HIT,source,None,skill,
                                   amount=None if hit is None else int(hit),direct=True,hit=True,
                                   damage_type=params.get("damage_type",
                                       "physical" if skill.category is Kind.WEAPONSKILL else "magic")))
        self._drain()

    def _emit(self, event):
        self.events.append((self.now, event))
        if listeners := self.subscriptions.get(event.kind):
            self._pending.append((event,tuple(sorted(listeners))))
        if self.observer:
            self.observer(self, event)

    def _drain(self):
        if self._draining or not self._pending:
            return
        self._draining = True
        try:
            # Effects enqueue follow-up events rather than recursively invoking listeners.
            idx = 0
            while idx < len(self._pending):
                if idx > 10000:
                    raise RuntimeError("Event feedback loop")
                event, listeners = self._pending[idx]
                idx += 1
                for uid in listeners:
                    if inst := self.instances.get(uid):
                        self._fire(inst, event)
            self._pending.clear()
        finally:
            self._draining = False

    def _tick(self):
        self._last_tick = self.now
        if self.natural_regen:
            for actor in self.actors.values():
                if actor.alive and actor.hp < actor.max_hp:
                    raw = int(actor.base_hp*.01)
                    before = actor.hp
                    actor.hp = min(actor.max_hp,actor.hp+raw)
                    self._emit(CombatEvent(EventKind.HEAL_RESOLVED,actor,actor,amount=raw,
                                           effective=actor.hp-before,name="naturalHeal"))
                    self._hp_event(actor,before)
        for (target,name),(expires,amount,_) in tuple(self.dots.items()):
            if expires > self.now and (target,name) in self.dots:
                self.damage(target,amount,"dot",name)
        for uid in sorted(self.subscriptions[EventKind.TICK]):
            if inst := self.instances.get(uid):
                self._fire(inst,CombatEvent(EventKind.TICK,inst.source,inst.holder,
                                            inst.skill,status_uid=uid))

    def _channel_tick(self, uid):
        if inst := self.instances.get(uid):
            self._fire(inst,CombatEvent(EventKind.CHANNEL_TICK,inst.source,inst.holder,
                                        inst.skill,status_uid=uid))
            if uid in self.instances and (inst.expires_at is None or
                    self.now+inst.spec.interval_ms <= inst.expires_at):
                self._schedule(self.now+inst.spec.interval_ms,-1,self._channel_tick,uid)

    def _fire(self, inst, event):
        if inst.uid not in self.instances or not inst.holder.alive:
            return
        for i, rule in enumerate(inst.spec.rules):
            if inst.uid not in self.instances:
                break
            if not any(t.kind is event.kind and (t.condition is None or t.condition(inst,event))
                       for t in rule.triggers):
                continue
            previous = inst.last_fired.get(i)
            if previous is not None and (rule.once or self.now - previous < rule.cooldown_ms):
                continue
            if inst.stacks < rule.consume:
                continue
            inst.stacks -= rule.consume
            inst.last_fired[i] = self.now
            ctx = EffectContext(self, inst.source, inst.selected, inst.skill,
                                status=inst, event=event)
            ctx.execute(*rule.effects)
            ctx.finish()

    def _hp_event(self, actor, before, source=None, skill=None):
        self._emit(CombatEvent(EventKind.HP_CHANGED,source,actor,skill,
                               hp_before=before,hp_after=actor.hp,max_hp=actor.max_hp))

    def _restore(self, ctx, target, amount, *, direct=False):
        if not target.alive or amount <= 0:
            return
        before = target.hp
        target.hp = min(target.max_hp,target.hp+amount)
        self._emit(CombatEvent(EventKind.HEAL_RESOLVED,ctx.source,target,ctx.skill,
                               amount,target.hp-before,direct=direct,
                               name=ctx.status.spec.id if ctx.status else "",
                               hp_before=before,hp_after=target.hp,max_hp=target.max_hp))
        if target.hp != before:
            self._hp_event(target,before,ctx.source,ctx.skill)

    def _key(self, spec, source):
        return spec.id, "" if spec.source_independent else source.id

    def _apply(self, ctx, spec, target, *, barrier_override=None, duration_override=None):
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
        for other in tuple(target.statuses.values()):
            if spec.exclusive_group and other.spec.exclusive_group == spec.exclusive_group:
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
        for rule in spec.rules:
            for trigger in rule.triggers:
                self.subscriptions[trigger.kind].add(inst.uid)
        if expires is not None:
            self._schedule(expires,0,self._end,inst.uid)
        if spec.interval_ms and (expires is None or self.now+spec.interval_ms <= expires):
            self._schedule(self.now+spec.interval_ms,-1,self._channel_tick,inst.uid)
        self._emit(CombatEvent(EventKind.APPLY,ctx.source,target,ctx.skill,
                               status_uid=inst.uid,name=spec.id,
                               hp_after=target.hp,max_hp=target.max_hp))
        return inst

    def _refresh_max_hp(self, target):
        before = target.hp
        new = int(target.base_hp*prod(1+s.spec.max_hp_ratio for s in target.statuses.values()))
        target.hp = min(new,target.hp+max(0,new-target.max_hp))
        target.max_hp = new
        self._hp_event(target,before)

    def copy_barrier(self, ctx, instance, target, remaining):
        if instance.barrier > 0 and remaining > 0:
            return self._apply(ctx,instance.spec,target,barrier_override=instance.barrier,
                               duration_override=ms(remaining))

    def set_hp(self, actor, hp):
        before = actor.hp
        actor.hp = min(actor.max_hp,max(0,int(hp)))
        self._hp_event(actor,before)

    def knock_out(self, actor):
        self.set_hp(actor,0)
        self._clear_dead(actor)

    def _clear_dead(self, actor):
        for inst in tuple(actor.statuses.values()):
            self._remove(inst)
        for key in tuple(self.dots):
            if key[0] == actor.id:
                del self.dots[key]

    def _end(self, uid, kind=EventKind.EXPIRE):
        if inst := self.instances.get(uid):
            self._fire(inst,CombatEvent(kind,inst.source,inst.holder,inst.skill,status_uid=uid))
            self._remove(inst)
            self._emit(CombatEvent(kind,inst.source,inst.holder,inst.skill,name=inst.spec.id))

    def _remove(self, inst):
        if self.instances.pop(inst.uid,None) is None:
            return
        inst.holder.statuses.pop(self._key(inst.spec,inst.source),None)
        for rule in inst.spec.rules:
            for trigger in rule.triggers:
                self.subscriptions[trigger.kind].discard(inst.uid)
        if inst.spec.max_hp_ratio:
            self._refresh_max_hp(inst.holder)

    def damage(self, target_id, amount, damage_type="magic", name="Damage"):
        targets = tuple(self.actors.values()) if target_id is None else (self.actors[target_id],)
        attack_id = None if damage_type == "dot" else next(self._ids)
        packet = [(a,self._mitigated(a,amount,damage_type,attack_id=attack_id))
                  for a in targets if a.alive]
        self._damage_batch(packet,damage_type,name,attack_id)

    def _damage_batch(self, packet, damage_type, name, attack_id):
        # Apply the entire attack before dispatching any reactive party heals.
        results, broken = [], []
        for target, amount in packet:
            if not target.alive:
                continue
            incoming = remaining = max(0,int(amount))
            for inst in sorted(target.statuses.values(),key=lambda s:(s.applied_at,s.uid)):
                if not inst.barrier or not remaining:
                    continue
                used = min(inst.barrier,remaining)
                inst.barrier -= used
                remaining -= used
                if inst.barrier == 0:
                    broken.append(inst)
            if target.hp-remaining <= 0:
                for uid in sorted(self.subscriptions[EventKind.LETHAL]):
                    if inst := self.instances.get(uid):
                        self._fire(inst,CombatEvent(EventKind.LETHAL,target=target,amount=remaining))
            floor = max((s.spec.hp_floor for s in target.statuses.values()),default=0)
            before = target.hp
            target.hp = max(floor,target.hp-remaining)
            event = CombatEvent(EventKind.DAMAGE_RECEIVED,target=target,amount=remaining,
                                effective=before-target.hp,damage_type=damage_type,name=name,
                                hit=incoming>0,hp_before=before,
                                hp_after=target.hp,max_hp=target.max_hp,attack_id=attack_id)
            if not incoming and attack_id is not None:
                for inst in target.statuses.values():
                    if inst.reserved == attack_id:
                        inst.reserved = None
            results.append(event)
        # Capture HP at impact, not at the time a delayed listener runs.
        for event in results:
            self._emit(event)
            self._emit(CombatEvent(EventKind.HP_CHANGED,target=event.target,
                                   hp_before=event.hp_before,hp_after=event.hp_after,max_hp=event.max_hp))
        for inst in broken:
            self._fire(inst,CombatEvent(EventKind.SHIELD_BROKEN,inst.source,inst.holder,
                                        inst.skill,status_uid=inst.uid))
            if not inst.barrier:
                self._remove(inst)
        for event in results:
            if not event.target.alive:
                self._clear_dead(event.target)
        self._drain()
