"""Readable Python DSL. Builders run at import time, not per combat event."""
from .model import (
    ActionFilter, ApplyStatus, BindLink, Custom, Direction, EventKind, EventFraction,
    Field, FullHP, Heal, HPScaled, Kind, Linked, MaxHPFraction, Modifier, PerStack,
    Potency, PreviousHealFraction, RefillBarrier, ReleaseStatus, RemoveStatus,
    Rule, SkillSpec, Snapshot, StatusRef, StatusSpec, StoreEvent, StoredDamage,
    Target, Trigger,
)

SELF, SELECTED, HOLDER, PARTY, EVENT_TARGET = (
    Target.SELF, Target.SELECTED, Target.HOLDER, Target.PARTY, Target.EVENT_TARGET
)
SPELL, ABILITY, WEAPONSKILL = Kind.SPELL, Kind.ABILITY, Kind.WEAPONSKILL

def ms(seconds: float) -> int:
    return round(seconds * 1000)

def amount(value):
    return Potency(value) if isinstance(value, (int, float)) else value

def heal(value, target=SELECTED, *, magic=None, tag=None, snapshot=Snapshot.LIVE,
         coefficient=1):
    return Heal(amount(value), target, magic, tag, snapshot, coefficient)

def status(id, duration, *, stacks=0, rules=(), modifiers=(), barrier=None,
           **kwargs):
    return StatusSpec(id, None if duration is None else ms(duration), stacks,
                      tuple(rules), tuple(modifiers),
                      None if barrier is None else amount(barrier), **kwargs)

def apply(spec, target=SELECTED):
    return ApplyStatus(spec, target)

def on(trigger, *effects, cooldown=0, consume=0, once=False):
    triggers = (trigger,) if isinstance(trigger, Trigger) else tuple(trigger)
    return Rule(triggers, effects, ms(cooldown), consume, once)

def tick():
    return Trigger(EventKind.TICK, current=True)

def channel_tick():
    return Trigger(EventKind.CHANNEL_TICK, current=True)

def expire():
    return Trigger(EventKind.EXPIRE, current=True)

def release():
    return Trigger(EventKind.RELEASE, current=True)

def received(*, damage_type=None):
    return Trigger(EventKind.DAMAGE_RECEIVED, target=HOLDER, damage_type=damage_type)

def broken():
    return Trigger(EventKind.SHIELD_BROKEN, current=True)

def action_filter(*, kind=None, ids=(), tags=()):
    return ActionFilter(kind, frozenset(ids), frozenset(tags))

def action(*, filter=None, hit=False):
    return Trigger(EventKind.ACTION_HIT if hit else EventKind.ACTION_RESOLVED,
                   actor=SELF, action=filter)

def healed(*, filter=None, actor=None, target=None, direct=True):
    return Trigger(EventKind.HEAL_RESOLVED, actor=actor, target=target,
                   action=filter, direct=direct)

def hp_below(threshold, *, inclusive=True):
    return (Trigger(EventKind.HP_CHANGED, target=HOLDER, hp_threshold=threshold,
                    inclusive=inclusive),
            Trigger(EventKind.APPLY, current=True, hp_threshold=threshold,
                    inclusive=inclusive))

def remove(id=None, target=HOLDER, *, own=True):
    return RemoveStatus(StatusRef(id, target, own))

def settle(id, target=SELF):
    return ReleaseStatus(StatusRef(id, target))

def outgoing(multiplier=1, **kwargs):
    return Modifier(Direction.OUTGOING, multiplier, **kwargs)

def incoming(multiplier=1, **kwargs):
    return Modifier(Direction.INCOMING, multiplier, **kwargs)

def mitigation(multiplier, damage_type=None):
    return Modifier(Direction.DAMAGE_TAKEN, multiplier, damage_type=damage_type)

def buff(id, duration, *modifiers, target=SELF, stacks=0, **kwargs):
    return apply(status(id, duration, modifiers=modifiers, stacks=stacks, **kwargs), target)

def mit(id, duration, multiplier, target=SELF, *, damage_type=None, **kwargs):
    return buff(id, duration, mitigation(multiplier, damage_type), target=target, **kwargs)

def hot(id, potency, duration, target=SELECTED, *, snapshot=Snapshot.BOTH,
        magic=None, modifiers=(), coefficient=1, **kwargs):
    return apply(status(id, duration, rules=(on(tick(), heal(potency, HOLDER,
                         magic=magic, snapshot=snapshot, coefficient=coefficient)),),
                        modifiers=modifiers, snapshot=snapshot, **kwargs), target)

def channel_hot(id, potency, duration, target=SELECTED, *, interval=3):
    return apply(status(id,duration,interval_ms=ms(interval),
                        rules=(on(channel_tick(),heal(potency,HOLDER)),)),target)

def delayed(id, potency, duration, target=SELECTED, *, threshold=None, inclusive=True,
            effects=()):
    triggers = (expire(),) + (() if threshold is None else hp_below(
        threshold, inclusive=inclusive))
    return apply(status(id, duration, rules=(on(triggers,
                         heal(potency, HOLDER, snapshot=Snapshot.BOTH), *effects,
                         remove(), once=True),), snapshot=Snapshot.BOTH), target)

def barrier(id, value, duration, target=SELECTED, *, rules=(), **kwargs):
    return apply(status(id, duration, barrier=value, rules=rules, **kwargs), target)

def stacked_barrier(id, potency, final_potency, duration, target=SELECTED):
    return barrier(id, potency, duration, target, stacks=5,
                   rules=(on(broken(), RefillBarrier(), consume=1),
                          on(expire(), heal(PerStack(final_potency), HOLDER,
                                             snapshot=Snapshot.BOTH))),
                   snapshot=Snapshot.BOTH)

def full_hp():
    return FullHP()

def skill(job, key, name, category, *effects, aliases=(), tags=(), cost=None,
          event_only=False, pet=False):
    return SkillSpec(f"{job}.{key}", job, name, category, effects, frozenset(tags),
                     tuple(aliases), cost, event_only, pet)

def define_skill(job, key, name, category, **kwargs):
    def decorate(factory):
        result = factory()
        effects = result if isinstance(result, tuple) else (result,)
        return skill(job, key, name, category, *effects, **kwargs)
    return decorate
