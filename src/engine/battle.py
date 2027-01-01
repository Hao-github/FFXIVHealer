"""Event-driven encounter execution, status lifetime and unified HP settlement.
Runtime times are integer milliseconds; the input layer converts seconds.
"""
from collections import defaultdict, deque
from functools import partial, wraps
from heapq import heappop, heappush
from itertools import count
from random import Random

from src.config import SHIELD_OVERWRITE_PRIORITY
from src.skills.dsl.model import Direction, EventKind
from .context import EffectContext
from .models import CombatEvent, StatusInstance


def settlement(method):
    """Dispatch reactions after the outermost state-changing operation completes."""
    @wraps(method)
    def run(battle, *args, **kwargs):
        battle._depth += 1
        try:
            result = method(battle, *args, **kwargs)
        finally:
            battle._depth -= 1
        if not battle._depth and battle._pending:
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
        factor. One-hit mitigation only applies to the direct packet. Landing
        completes all HP changes and status applications before queued reactions.
        """
        targets = self.actors if target is None else (target,)
        changes, factors = [], []
        attack_id = next(self._seq)
        for actor in targets:
            if actor.hp <= 0:
                continue
            factor = actor.damage_factors[damage_type]
            factor *= actor.magic_defense if damage_type == "magic" else actor.physical_defense
            direct_factor = factor
            if amount > 0:
                for inst, mod in actor.next_hit:
                    if inst.reserved in (None, attack_id) and mod.damage_type in (None, damage_type):
                        inst.reserved = attack_id
                        direct_factor *= mod.multiplier
            changes.append((actor, -max(0, amount*direct_factor), amount))
            if statuses:
                factors.append((actor, factor))
        attachments = [(actor, definition(factor) if callable(definition) else definition)
                       for definition in statuses for actor, factor in factors]

        settle = partial(self.resolve_hp, changes, damage_type=damage_type, name=name, attack_id=attack_id)
        if attachments:
            @settlement
            def land(battle):
                settle()
                for actor, spec in attachments:
                    battle.apply(spec, actor)
            callback = partial(land, self)
        else:
            callback = settle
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
        replaced = {}
        if spec.barrier is not None:
            value = ctx.value(spec.barrier, holder, allow_crit=False)[0] if barrier_override is None else barrier_override
            if not value:
                return
            if ctx and ctx.convert_barrier:
                self.resolve_hp(((holder, value, None),), source=source, skill=skill, direct=True)
                return
            conflicts = [s for s in holder.shields if s.barrier and (s.spec.id == spec.id
                         or spec.barrier_group and s.spec.barrier_group == spec.barrier_group)]
            rank = SHIELD_OVERWRITE_PRIORITY.get(spec.id, 0)
            if any(s.barrier > value if s.spec.id == spec.id else
                   SHIELD_OVERWRITE_PRIORITY.get(s.spec.id, 0) > rank for s in conflicts):
                return
            replaced.update((s.key, s) for s in conflicts)
        if spec.exclusive_group:
            for inst in tuple(holder.statuses.values()):
                if inst.spec.exclusive_group == spec.exclusive_group:
                    replaced[inst.key] = inst
        if previous := holder.statuses.get(key):
            replaced[previous.key] = previous
        for inst in replaced.values():
            self.remove(inst, refresh=False)
        if replaced and spec.snapshot:
            holder.refresh()
        expires = None if duration is None else self.now + duration
        inst = StatusInstance(next(self._seq), key, spec, holder, source, skill,
                              ctx.selected if ctx else holder, self.now, expires,
                              stacks=spec.stacks,
                              barrier=value, original_barrier=value)
        if source and spec.snapshot:
            inst.snapshot_factor = source.potency * source.healing_multiplier(
                Direction.OUTGOING, skill, use=ctx._use)
            inst.snapshot_factor *= holder.healing_multiplier(Direction.INCOMING, skill, use=ctx._use)
            if skill.pet:
                inst.snapshot_factor *= source.pet_coefficient
            inst.critical = ctx.critical
        if spec.tick_value is not None and not callable(spec.tick_value):
            if spec.tick_value <= 0:
                inst.tick_amount = spec.tick_value
            elif inst.snapshot_factor is not None:
                inst.tick_amount = spec.tick_value * inst.snapshot_factor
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
            ctx = EffectContext(self, inst.source, inst.selected, inst.skill, status=inst, event=event)
            ctx.execute(*rule.effects)
            ctx.finish()
