"""Event-driven HP simulation: actor state, event queue, server ticks and settlement.
Public scheduling uses seconds; the internal clock uses integer milliseconds.
Status effects and reactive combat mechanics are added separately.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush
from itertools import count
from math import isfinite
from numbers import Real
from random import Random
from typing import NamedTuple

from src.config import CRIT_MULTIPLIER, PET_COEFFICIENT
from src.skills.dsl import ms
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
    links: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.base_hp <= 0 or not isfinite(self.potency) or self.potency < 0:
            raise ValueError("HP must be positive and healing coefficient nonnegative")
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
            return tuple(self.battle.actors.values())
        if selector is Target.SELF:
            actor = self.source
        elif selector is Target.SELECTED:
            actor = self.selected
        elif selector is Target.HOLDER:
            actor = self.holder
        elif isinstance(selector, Linked):
            actor = self.battle.actors.get(self.source.links.get(selector.key))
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
    """Own actors and a deterministic millisecond event heap for one encounter."""
    def __init__(self, actors, *, seed=None, tick_phase=None, crit_rate=0.0, observer=None,
                 natural_regen=False,
                 record_events=True, observe_kinds=None):
        """Sample tick phases with seed; observation and log filters never disable mechanics."""
        actors = tuple(actors)
        self.actors = {a.id: a for a in actors}
        if len(self.actors) != len(actors):
            raise ValueError("Duplicate actor ID")
        self.now = 0
        rng = Random(seed)
        if not 0 <= crit_rate <= 1:
            raise ValueError("crit_rate must be in [0, 1]")
        self.crit_rate = crit_rate
        # The independent stream never changes the sampled server tick phases.
        self.crit_rng = Random(f"{seed!r}:critical" if seed is not None else None) if crit_rate else None
        phase = rng.randrange(3000)
        self.tick_phase = phase if tick_phase is None else ms(tick_phase)
        if not 0 <= self.tick_phase < 3000:
            raise ValueError("tick_phase must be in [0, 3)")
        self.observer = observer
        self.record_events = record_events
        self.observe_kinds = None if observe_kinds is None else frozenset(observe_kinds)
        # Countdown scheduling must not depend on whether the event log is enabled.
        self._has_emitted = False
        self.events: list[tuple[int, CombatEvent]] = []
        # One shared HoT/DoT phase, independent life-regeneration phase per actor.
        self.regen_phases = {a.id: rng.randrange(3000) for a in actors} if natural_regen else {}
        # Expiry (0), action/impact (1), server tick (2); sequence breaks remaining ties.
        self._queue = []
        self._seq = count()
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
        """Queue a resolved cast; params describe hits and optional action flags."""
        self._schedule_input(time, self.cast, source, skill, target, params)

    def schedule_damage(self, time, target, amount, damage_type="magic", name="Damage"):
        """Queue immediate damage in seconds; target=None selects the party."""
        self._schedule_input(time, self.damage, target, amount, damage_type, name)

    def _mitigated(self, target, amount, damage_type):
        """Direct damage uses actor defense; prepared DoTs already include mitigation."""
        if damage_type == "dot":
            return amount
        return amount * (target.magic_defense if damage_type == "magic" else target.physical_defense)

    def schedule_raid_damage(self, prepare_time, delay, target, amount, damage_type="magic",
                             name="Damage", dot=None):
        """Queue preparation and delayed impact; dot describes an optional per-tick follow-up."""
        if delay < 0:
            raise ValueError("Damage delay cannot be negative")
        self._schedule_input(prepare_time,self._prepare_damage,ms(delay),target,amount,
                       damage_type,name,dot)
        self._horizon = max(self._horizon, ms(prepare_time)+ms(delay)+(ms(dot["duration"]) if dot else 0))

    def _prepare_damage(self, delay, target_id, amount, damage_type, name, dot):
        """Snapshot each target's mitigation and DoT damage before scheduling impact."""
        targets = self.actors.values() if target_id is None else (self.actors[target_id],)
        packet = []
        for target in targets:
            reduced = self._mitigated(target, amount, damage_type)
            prepared_dot = None if not dot else (
                self._mitigated(target, dot["value"], damage_type),
                dot["duration"], dot.get("name","DoT"), dot.get("dispellable",False), dot["value"])
            packet.append((target,amount,reduced,prepared_dot))
        self._schedule(self.now+delay,1,self._impact,tuple(packet),damage_type,name)

    def _impact(self, packet, damage_type, name):
        """Apply the whole damage packet, then attach its DoTs to surviving targets."""
        self._damage_batch((p[:3] for p in packet), damage_type, name)
        for actor,_,_,dot in packet:
            if dot and actor.hp > 0:
                self._apply_dot(actor.id,dot[0],ms(dot[1]),*dot[2:])

    def schedule_dot(self, time, target, amount, duration, name="DoT", dispellable=False):
        """Queue an already prepared DoT; duration is seconds."""
        self._schedule_input(time,self._apply_dot,target,amount,ms(duration),name,dispellable)
        self._horizon = max(self._horizon, ms(time)+ms(duration))

    def _apply_dot(self, target, amount, duration, name, dispellable, raw_amount=None):
        """Refresh the target/name DoT and schedule its millisecond expiration."""
        if self.actors[target].hp <= 0 or duration <= 0:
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
        self.now = end
        return self

    def cast(self, source_id, skill, target_id=None, params=None):
        """Execute the supplied resolved action and dispatch one action event plus each landed hit."""
        source = self.actors[source_id]
        target = self.actors[target_id or source_id]
        params = params or {}
        if source.hp <= 0 or not params.get("success", True):
            return
        ctx = EffectContext(self,source,target,skill,params=params)
        hits = 0
        if "attack" in skill.tags:
            hits = params.get("hits", 1)
            if not isinstance(hits, Real) or int(hits) != hits or hits < 0:
                raise ValueError("hits must be a nonnegative integer")
            hits = int(hits)
        ctx.hit_count = hits
        ctx.execute(*skill.effects)
        self._publish(EventKind.ACTION_RESOLVED,source,target,skill,
                      direct=True,cost=skill.cost,hit=bool(hits))
        for _ in range(hits):
            self._publish(EventKind.ACTION_HIT,source,None,skill,direct=True,hit=True)

    def _publish(self, kind, *args, **kwargs):
        """Avoid constructing unobserved events when the log is disabled."""
        self._has_emitted = True
        if self.record_events or self._observes(kind):
            self._emit(CombatEvent(kind, *args, **kwargs))

    def _observes(self, kind):
        return self.observer is not None and (self.observe_kinds is None or kind in self.observe_kinds)

    def _emit(self, event):
        self._has_emitted = True
        if self.record_events:
            self.events.append((self.now, event))
        if self._observes(event.kind):
            self.observer(self, event)

    def _regen(self, actor):
        """Recover 1% of base HP on this actor's independent three-second tick."""
        if 0 < actor.hp < actor.max_hp:
            self._restore(actor, actor.base_hp // 100, source=actor, name="naturalHeal")

    def _tick(self):
        """Settle active DoTs on the shared server phase (also used by future HoTs)."""
        for (target, name), (expires, amount, _, raw) in tuple(self.dots.items()):
            if expires > self.now and (target, name) in self.dots:
                self._damage_batch(((self.actors[target], raw, amount),), "dot", name)

    def _restore(self, target, amount, *, source=None, skill=None, name="", direct=False):
        """Clamp healing to maximum HP while preserving overhealing in the event log."""
        if target.hp <= 0 or amount <= 0:
            return
        before = target.hp
        target.hp = min(target.max_hp, target.hp + amount)
        self._publish(EventKind.HEAL_RESOLVED, source, target, skill, amount,
                      target.hp-before, direct=direct, name=name,
                      hp_before=before, hp_after=target.hp, max_hp=target.max_hp)
        if target.hp != before:
            self._publish(EventKind.HP_CHANGED, source, target, skill,
                          hp_before=before, hp_after=target.hp, max_hp=target.max_hp)

    def damage(self, target_id, amount, damage_type="magic", name="Damage"):
        """Settle immediate single-target or party damage."""
        targets = self.actors.values() if target_id is None else (self.actors[target_id],)
        self._damage_batch(((a, amount, self._mitigated(a, amount, damage_type))
                            for a in targets), damage_type, name)

    def _damage_batch(self, packet, damage_type, name):
        """Settle every target before publishing any event from a party attack."""
        results = []
        for target, raw, amount in packet:
            if target.hp <= 0:
                continue
            incoming = max(0, int(amount))
            before = target.hp
            target.hp = max(0, before-incoming)
            if not target.hp:
                for key in tuple(self.dots):
                    if key[0] == target.id:
                        del self.dots[key]
            results.append(CombatEvent(
                EventKind.DAMAGE_RECEIVED, target=target, amount=incoming,
                effective=before-target.hp, damage_type=damage_type, name=name,
                hit=incoming>0, hp_before=before, hp_after=target.hp,
                max_hp=target.max_hp, raw_amount=raw, reduced_pct=amount/raw if raw else 1))
        for event in results:
            self._emit(event)
            self._publish(EventKind.HP_CHANGED, target=event.target,
                          hp_before=event.hp_before, hp_after=event.hp_after, max_hp=event.max_hp)
