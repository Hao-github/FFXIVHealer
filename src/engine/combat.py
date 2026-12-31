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
from math import isfinite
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
    hp_delta: int = 0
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

    @property
    def label(self):
        return self.name or (self.skill.name if self.skill else self.kind.name)

def matches(filter: ActionFilter | None, skill: SkillSpec, tag=None, magic=None):
    if filter is None:
        return True
    kind = Kind.SPELL if magic is True else Kind.ABILITY if magic is False else skill.category
    return ((filter.kind is None or filter.kind is kind)
            and (not filter.ids or skill.id in filter.ids)
            and (not filter.tags or filter.tags <= (skill.tags | ({tag} if tag else set()))))

class EffectContext:
    """Scope of a single cast or triggered rule. No mutable catalog objects."""
    def __init__(self, battle, source, selected, skill, *, status=None, event=None,
                 params=None):
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.status, self.event = status, event
        self.params = params or {}
        self.last_heals = {}
        self._modifiers = {}
        self._spent = set()
        self.cost = skill.cost

    @property
    def holder(self):
        return self.status.holder if self.status else self.selected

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

    def find(self, id, actor=None, *, own=True):
        actor = actor or self.holder
        return next((s for s in actor.statuses.values()
                     if s.spec.id == id and (not own or s.source is self.source)), None)

    def execute(self, *effects):
        for effect in effects:
            self.battle._effect(self, effect)

    def discard(self, instance):
        self.battle._remove(instance, EndReason.CONSUMED)

    def apply(self, spec, actor=None):
        return self.battle._apply(self, spec, actor or self.holder)

    def heal(self, value, actor=None, *, magic=None):
        from src.skills.dsl import amount
        return self.battle._heal(self, Heal(amount(value), magic=magic),
                                 actor or self.holder)

    def diagnostic(self, message):
        self.battle.diagnostics.add(f"{self.skill.id}: {message}")

    def modifiers(self, actor, direction, *, tag=None, magic=None):
        key = (actor.id, direction, tag, magic)
        if key in self._modifiers:
            return self._modifiers[key]
        result = []
        for inst in tuple(actor.statuses.values()):
            for idx, mod in enumerate(inst.spec.modifiers):
                if mod.direction is not direction or not matches(mod.action, self.skill, tag, magic):
                    continue
                # A use is shared by every effect and recipient of this cast.
                token = (inst.uid, idx)
                if mod.consume and token not in self._spent:
                    if inst.stacks < mod.consume:
                        continue
                    inst.stacks -= mod.consume
                    self._spent.add(token)
                if mod.free_cost:
                    self.cost = None
                result.append(mod)
        self._modifiers[key] = tuple(result)
        return self._modifiers[key]

    def multiplier(self, actor, direction, *, tag=None, magic=None):
        result = 1.0
        for mod in self.modifiers(actor, direction, tag=tag, magic=magic):
            result *= mod.multiplier
        return result

    def finish(self):
        for uid, _ in self._spent:
            inst = self.battle.instances.get(uid)
            if inst and inst.stacks == 0:
                self.battle._remove(inst, EndReason.CONSUMED)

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

    def _schedule(self, when, priority, callback, *args):
        heappush(self._queue, (when, priority, next(self._seq), callback, args))

    def schedule_action(self, time, source, skill, target=None, **params):
        self._schedule(ms(time), 1, self.cast, source, skill, target, params)

    def schedule_damage(self, time, target, amount, damage_type="magic", name="Damage"):
        self._schedule(ms(time), 1, self.damage, target, amount, damage_type, name)

    def _mitigated(self,target,amount,damage_type):
        reduced=float(amount)
        if damage_type=="dot":
            return reduced
        reduced *= target.magic_defense if damage_type=="magic" else target.physical_defense
        for status in target.statuses.values():
            for mod in status.spec.modifiers:
                if mod.direction is Direction.DAMAGE_TAKEN and (
                    mod.damage_type is None or mod.damage_type==damage_type):
                    reduced *= mod.multiplier
        return reduced

    def schedule_raid_damage(self, prepare_time, delay, target, amount, damage_type="magic",
                             name="Damage", dot=None):
        self._schedule(ms(prepare_time),1,self._prepare_damage,ms(delay),target,amount,
                       damage_type,name,dot)

    def _prepare_damage(self,delay,target_id,amount,damage_type,name,dot):
        targets=self.actors.values() if target_id is None else (self.actors[target_id],)
        for target in targets:
            reduced=self._mitigated(target,amount,damage_type)
            prepared_dot=None
            if dot:
                prepared_dot=(self._mitigated(target,dot["value"],damage_type),
                              dot["duration"],dot.get("name","DoT"))
            self._schedule(self.now+delay,1,self._impact,target.id,reduced,damage_type,name,
                           prepared_dot)

    def _impact(self,target,amount,damage_type,name,dot):
        self.damage(target,amount,damage_type,name,True)
        if dot and self.actors[target].alive:
            self.schedule_dot(self.now/1000,target,dot[0],dot[1],dot[2])

    def schedule_dot(self, time, target, amount, duration, name="DoT"):
        start, end = ms(time), ms(time+duration)
        phase = self.tick_phase
        first = phase + ((start-phase+2999)//3000)*3000
        for t in range(first,end,3000):
            self._schedule(t,2,self.damage,target,amount,"dot",name)

    def run(self, until=None):
        # Bound periodic work to a scenario's external timeline, unless explicitly extended.
        if until is None:
            if not self._queue:
                return self
            end = max(item[0] for item in self._queue)
        else:
            end = ms(until)
        start = min(self.now, min((q[0] for q in self._queue), default=self.now))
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
        params = params or {}
        if not source.alive or not params.get("success", True):
            return
        if skill.event_only and "attack" not in skill.tags and not skill.effects:
            self.diagnostics.add(f"{skill.id}: metadata-only action; effects not simulated")
        ctx = EffectContext(self, source, target, skill, params=params)
        ctx.execute(*skill.effects)
        ctx.finish()
        self._emit(CombatEvent(EventKind.ACTION_RESOLVED, source, target, skill,
                               direct=True, cost=ctx.cost))
        if "attack" in skill.tags:
            hits = params.get("hits")
            if hits is None:
                hits = (params.get("damage"),)
            elif isinstance(hits, Real):
                if int(hits)!=hits or hits<0:
                    raise ValueError("hits must be a nonnegative integer or list of damage amounts")
                hits = (params.get("damage"),) * int(hits)
            for hit in hits:
                self._emit(CombatEvent(EventKind.ACTION_HIT, source, None, skill,
                                       amount=None if hit is None else int(hit),
                                       direct=True,
                                       damage_type=params.get("damage_type", "physical"
                                           if skill.category is Kind.WEAPONSKILL else "magic")))
        self._drain()

    def _emit(self, event):
        self.events.append((self.now, event))
        self._pending.append((event, tuple(sorted(self.subscriptions[event.kind]))))
        if self.observer:
            self.observer(self, event)

    def _drain(self):
        if self._draining:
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
                    raw = int(actor.base_hp * .01)
                    effective = min(raw,actor.max_hp-actor.hp)
                    actor.hp += effective
                    self._emit(CombatEvent(EventKind.HEAL_RESOLVED,actor,actor,amount=raw,
                                           effective=effective,name="naturalHeal"))
                    if effective:
                        self._emit(CombatEvent(EventKind.HP_CHANGED,target=actor))
        for uid in sorted(self.subscriptions[EventKind.TICK]):
            if inst := self.instances.get(uid):
                self._fire(inst, CombatEvent(EventKind.TICK, inst.source, inst.holder,
                                              inst.skill, status_uid=uid))

    def _channel_tick(self, uid):
        if inst := self.instances.get(uid):
            self._fire(inst,CombatEvent(EventKind.CHANNEL_TICK,inst.source,inst.holder,
                                        inst.skill,status_uid=uid))
            if uid in self.instances and (inst.expires_at is None or
                    self.now+inst.spec.interval_ms < inst.expires_at):
                self._schedule(self.now+inst.spec.interval_ms,2,self._channel_tick,uid)

    def _trigger_matches(self, inst, trigger, event):
        if trigger.kind is not event.kind:
            return False
        if trigger.current and event.status_uid != inst.uid:
            return False
        refs = {Target.SELF: inst.source, Target.HOLDER: inst.holder,
                Target.SELECTED: inst.selected}
        if trigger.actor is not None and event.actor is not refs.get(trigger.actor):
            return False
        if trigger.target is not None and event.target is not refs.get(trigger.target):
            return False
        if trigger.direct and not event.direct:
            return False
        if trigger.action is not None and (event.skill is None or
                                           not matches(trigger.action, event.skill)):
            return False
        if trigger.damage_type and trigger.damage_type != event.damage_type:
            return False
        if trigger.hp_threshold is not None:
            ratio = inst.holder.hp / inst.holder.max_hp
            if ratio > trigger.hp_threshold or (ratio == trigger.hp_threshold and
                                                not trigger.inclusive):
                return False
        return True

    def _fire(self, inst, event):
        if inst.uid not in self.instances or not inst.holder.alive:
            return
        for i, rule in enumerate(inst.spec.rules):
            if inst.uid not in self.instances:
                break
            if not any(self._trigger_matches(inst, t, event) for t in rule.triggers):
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

    def _value(self, ctx, value, target):
        if isinstance(value, Potency):
            return value.value * ctx.source.potency, True
        if isinstance(value, FullHP):
            return target.max_hp - target.hp, False
        if isinstance(value, PerStack):
            return value.potency * ctx.source.potency * (ctx.status.stacks if ctx.status else 0), True
        if isinstance(value, HPScaled):
            f = min(1, max(0, (1 - target.hp / target.max_hp) / (1 - value.threshold)))
            return (value.minimum + (value.maximum - value.minimum) * f) * ctx.source.potency, True
        if isinstance(value, EventFraction):
            e = ctx.event
            if e is None or e.amount is None:
                ctx.diagnostic("requires actual event damage/healing amount")
                return 0, False
            return (e.effective if value.field is Field.EFFECTIVE_HEAL else e.amount) * value.fraction, False
        if isinstance(value, MaxHPFraction):
            return (ctx.source if value.source else target).max_hp * value.fraction, False
        if isinstance(value, PreviousHealFraction):
            raw, critical = ctx.last_heals.get(target.id, (0, False))
            return raw * value.fraction if critical or not value.critical_only else 0, False
        if isinstance(value, StoredDamage):
            return value.potency * ctx.source.potency, True
        raise TypeError(value)

    def _heal(self, ctx, effect, target):
        if not target.alive:
            return 0
        raw, scale = self._value(ctx, effect.amount, target)
        crit = False
        if scale:
            if effect.snapshot is not Snapshot.LIVE and ctx.status:
                raw *= ctx.status.source_multiplier
                crit = ctx.status.critical
            else:
                raw *= ctx.multiplier(ctx.source, Direction.OUTGOING,
                                      tag=effect.tag, magic=effect.magic)
                crit = any(m.force_crit for m in ctx.modifiers(ctx.source, Direction.OUTGOING,
                           tag=effect.tag, magic=effect.magic)) or bool(ctx.params.get("critical", False))
            if effect.snapshot is Snapshot.BOTH and ctx.status:
                raw *= ctx.status.target_multiplier
            else:
                raw *= ctx.multiplier(target, Direction.INCOMING,
                                      tag=effect.tag, magic=effect.magic)
            raw *= effect.coefficient * (ctx.source.crit_multiplier if crit else 1)
            if ctx.skill.pet:
                raw *= ctx.source.pet_coefficient
        if isinstance(effect.amount, StoredDamage) and ctx.status:
            raw += ctx.status.stored * effect.amount.fraction
            raw = min(raw, target.max_hp)
        raw = max(0, int(raw))
        ctx.last_heals[target.id] = (raw, crit)
        if not raw:
            return 0
        effective = min(raw, target.max_hp - target.hp)
        target.hp += effective
        self._emit(CombatEvent(EventKind.HEAL_RESOLVED, ctx.source, target, ctx.skill,
                               raw, effective, direct=ctx.status is None,
                               name=ctx.status.spec.id if ctx.status else ""))
        if effective:
            self._emit(CombatEvent(EventKind.HP_CHANGED, ctx.source, target, ctx.skill))
        return raw

    def _key(self, spec, source):
        return spec.id, "" if spec.source_independent else source.id

    def _apply(self, ctx, spec, target, *, barrier_override=None, duration_override=None):
        if not target.alive:
            return None
        key = self._key(spec, ctx.source)
        value = 0
        if spec.barrier is not None:
            raw, scale = self._value(ctx, spec.barrier, target) if barrier_override is None else (barrier_override, False)
            if scale:
                raw *= ctx.multiplier(ctx.source, Direction.OUTGOING)
                raw *= ctx.multiplier(target, Direction.INCOMING)
                raw *= spec.coefficient * (ctx.source.pet_coefficient if ctx.skill.pet else 1)
                if any(m.force_crit for m in ctx.modifiers(ctx.source, Direction.OUTGOING)) or ctx.params.get("critical", False):
                    raw *= ctx.source.crit_multiplier
            value = max(0, int(raw))
            if value == 0:
                return None
            if any(m.convert_barrier for m in ctx.modifiers(ctx.source, Direction.OUTGOING)):
                # Already calculated shield value; convert it without a second modifier pass.
                self.heal_fixed(ctx, target, value)
                return None
            for existing in tuple(target.statuses.values()):
                if existing.barrier and (existing.spec.barrier_group and
                        existing.spec.barrier_group == spec.barrier_group or
                        self._key(existing.spec, existing.source) == key):
                    if existing.barrier > value:
                        return None
                    self._remove(existing, EndReason.REPLACED)
        if spec.exclusive_group:
            for other in tuple(target.statuses.values()):
                if other.spec.exclusive_group == spec.exclusive_group:
                    self._remove(other, EndReason.REPLACED)
        if old := target.statuses.get(key):
            self._remove(old, EndReason.REPLACED)
        duration = spec.duration_ms if duration_override is None else duration_override
        expires = None if duration is None else self.now + duration
        inst = StatusInstance(next(self._ids), spec, ctx.source, target, ctx.skill,
                              ctx.selected, expires, spec.stacks, self.now, barrier=value,
                              original_barrier=value)
        if spec.snapshot is not Snapshot.LIVE:
            inst.source_multiplier = ctx.multiplier(ctx.source, Direction.OUTGOING)
            inst.critical = any(m.force_crit for m in ctx.modifiers(ctx.source, Direction.OUTGOING)) or bool(ctx.params.get("critical", False))
            if spec.snapshot is Snapshot.BOTH:
                inst.target_multiplier = ctx.multiplier(target, Direction.INCOMING)
        if spec.max_hp_ratio:
            inst.hp_delta = int(target.max_hp * spec.max_hp_ratio)
            target.max_hp += inst.hp_delta
            target.hp += inst.hp_delta
        target.statuses[key] = inst
        self.instances[inst.uid] = inst
        for rule in spec.rules:
            for trigger in rule.triggers:
                self.subscriptions[trigger.kind].add(inst.uid)
        if expires is not None:
            self._schedule(expires, 0, self._end, inst.uid, EndReason.EXPIRED)
        if spec.interval_ms and (expires is None or self.now + spec.interval_ms < expires):
            self._schedule(self.now+spec.interval_ms,2,self._channel_tick,inst.uid)
        self._emit(CombatEvent(EventKind.APPLY, ctx.source, target, ctx.skill,
                               status_uid=inst.uid, name=spec.id))
        if inst.hp_delta:
            self._emit(CombatEvent(EventKind.HP_CHANGED, ctx.source, target, ctx.skill))
        return inst

    def heal_fixed(self, ctx, target, value):
        if not target.alive or value <= 0:
            return
        effective = min(value, target.max_hp - target.hp)
        target.hp += effective
        self._emit(CombatEvent(EventKind.HEAL_RESOLVED, ctx.source, target, ctx.skill,
                               value, effective, direct=False))
        if effective:
            self._emit(CombatEvent(EventKind.HP_CHANGED, ctx.source, target, ctx.skill))

    def copy_barrier(self, ctx, instance, target, remaining):
        if instance.barrier > 0 and remaining > 0:
            return self._apply(ctx, instance.spec, target, barrier_override=instance.barrier,
                               duration_override=ms(remaining))

    def set_hp(self, actor, hp):
        actor.hp = min(actor.max_hp,max(0,int(hp)))
        self._emit(CombatEvent(EventKind.HP_CHANGED,target=actor))

    def knock_out(self, actor):
        self.set_hp(actor,0)
        for instance in tuple(actor.statuses.values()):
            self._remove(instance,EndReason.DEATH)

    def _end(self, uid, reason):
        if inst := self.instances.get(uid):
            if reason in (EndReason.EXPIRED, EndReason.RELEASED):
                event = CombatEvent(EventKind.EXPIRE if reason is EndReason.EXPIRED else EventKind.RELEASE,
                                    inst.source, inst.holder, inst.skill, status_uid=uid)
                self._fire(inst, event)
            self._remove(inst, reason)
            self._emit(CombatEvent(EventKind.EXPIRE if reason is EndReason.EXPIRED else EventKind.RELEASE, inst.source, inst.holder, inst.skill, name=inst.spec.id))

    def _remove(self, inst, reason):
        if self.instances.pop(inst.uid, None) is None:
            return
        inst.holder.statuses.pop(self._key(inst.spec, inst.source), None)
        for rules in inst.spec.rules:
            for trigger in rules.triggers:
                self.subscriptions[trigger.kind].discard(inst.uid)
        if inst.hp_delta:
            inst.holder.max_hp -= inst.hp_delta
            inst.holder.hp = min(inst.holder.hp, inst.holder.max_hp)
            self._emit(CombatEvent(EventKind.HP_CHANGED, inst.source, inst.holder, inst.skill))

    def _refs(self, ctx, ref):
        if ref.id is None:
            return (ctx.status,) if ctx.status and ctx.status.uid in self.instances else ()
        return tuple(s for a in ctx.targets(ref.target) for s in a.statuses.values()
                     if s.spec.id == ref.id and (not ref.own or s.source is ctx.source))

    def _effect(self, ctx, effect):
        if isinstance(effect, Heal):
            for target in ctx.targets(effect.target):
                self._heal(ctx, effect, target)
        elif isinstance(effect, ApplyStatus):
            for target in ctx.targets(effect.target):
                self._apply(ctx, effect.status, target)
        elif isinstance(effect, RemoveStatus):
            for inst in self._refs(ctx, effect.ref):
                self._remove(inst, EndReason.CONSUMED)
        elif isinstance(effect, ReleaseStatus):
            for inst in self._refs(ctx, effect.ref):
                self._end(inst.uid, EndReason.RELEASED)
        elif isinstance(effect, BindLink):
            for actor in ctx.targets(effect.target):
                ctx.source.links[effect.key] = actor.id
        elif isinstance(effect, RefillBarrier):
            if ctx.status:
                ctx.status.barrier = ctx.status.original_barrier
        elif isinstance(effect, StoreEvent):
            if ctx.status and ctx.event and ctx.event.amount is not None:
                ctx.status.stored += (ctx.event.effective if effect.field is Field.EFFECTIVE_HEAL
                                      else ctx.event.amount)
        elif isinstance(effect, Custom):
            effect.handler(ctx)
        else:
            raise TypeError(effect)

    def damage(self, target_id, amount, damage_type="magic", name="Damage", pre_mitigated=False):
        targets = tuple(self.actors.values()) if target_id is None else (self.actors[target_id],)
        for target in targets:
            if not target.alive:
                continue
            reduced = float(amount)
            if damage_type != "dot" and not pre_mitigated:
                reduced = self._mitigated(target,amount,damage_type)
            remaining = max(0, int(reduced))
            for inst in tuple(target.statuses.values()):
                if not inst.barrier or not remaining:
                    continue
                used = min(inst.barrier, remaining)
                inst.barrier -= used
                remaining -= used
                if inst.barrier == 0:
                    self._fire(inst, CombatEvent(EventKind.SHIELD_BROKEN, inst.source, target,
                                                  inst.skill, status_uid=inst.uid))
                    if not inst.barrier and not inst.spec.stacks and not any(
                            t.kind is EventKind.EXPIRE for r in inst.spec.rules for t in r.triggers):
                        self._remove(inst, EndReason.BROKEN)
                    elif not inst.barrier and inst.spec.expire_on_break:
                        self._end(inst.uid, EndReason.EXPIRED)
            if target.hp - remaining <= 0:
                for uid in sorted(self.subscriptions[EventKind.LETHAL]):
                    if inst := self.instances.get(uid):
                        self._fire(inst, CombatEvent(EventKind.LETHAL, target=target, amount=remaining))
            hp_floor = max((s.spec.hp_floor for s in target.statuses.values()), default=0)
            before = target.hp
            target.hp = max(hp_floor, target.hp - remaining)
            self._emit(CombatEvent(EventKind.DAMAGE_RECEIVED, target=target,
                                   amount=remaining, effective=before - target.hp,
                                   damage_type=damage_type, name=name))
            self._emit(CombatEvent(EventKind.HP_CHANGED, target=target))
            if not target.alive:
                for inst in tuple(target.statuses.values()):
                    self._remove(inst, EndReason.DEATH)
            self._drain()
