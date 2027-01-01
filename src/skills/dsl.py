"""Python builders compile effects once. No effect interpreter or name reflection."""
import re
from functools import partial
from .model import *

SELF, SELECTED, HOLDER, PARTY, EVENT_TARGET = (
    Target.SELF, Target.SELECTED, Target.HOLDER, Target.PARTY, Target.EVENT_TARGET
)
SPELL, ABILITY, WEAPONSKILL = Kind.SPELL, Kind.ABILITY, Kind.WEAPONSKILL

def ms(seconds):
    return round(seconds * 1000)

def heal(value, target=SELECTED, *, magic=None, tag=None):
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.heal(value, actor, magic=magic, tag=tag)
    return effect

def status(id, duration, *, stacks=0, rules=(), modifiers=(), barrier=None, **kwargs):
    return StatusSpec(id, None if duration is None else ms(duration), stacks,
                      tuple(rules), tuple(modifiers), barrier, **kwargs)

def apply(spec, target=SELECTED):
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.apply(spec, actor)
    return effect

def on(trigger, *effects, cooldown=0, consume=0, once=False):
    return Rule((trigger,) if isinstance(trigger, Trigger) else tuple(trigger),
                effects, ms(cooldown), consume, once)

def local(kind):
    return Trigger(kind, lambda inst, event: event.status_uid == inst.uid)

tick = partial(local, EventKind.TICK)
channel_tick = partial(local, EventKind.CHANNEL_TICK)
expire = partial(local, EventKind.EXPIRE)
release = partial(local, EventKind.RELEASE)
broken = partial(local, EventKind.SHIELD_BROKEN)

def received(*, damage_type=None, hp_loss=False, reserved=False):
    return Trigger(EventKind.DAMAGE_RECEIVED, lambda s,e: e.target is s.holder
                   and e.hit and (not hp_loss or e.effective > 0)
                   and (not reserved or e.attack_id is not None and s.reserved == e.attack_id)
                   and (damage_type is None or damage_type == e.damage_type))

def action_filter(*, kind=None, ids=(), tags=()):
    return ActionFilter(kind, frozenset(ids), frozenset(tags))

def action(*, filter=None, hit=False, landed=False):
    return Trigger(EventKind.ACTION_HIT if hit else EventKind.ACTION_RESOLVED,
                   lambda s,e: e.actor is s.source and (not landed or e.hit)
                   and (filter is None or filter.matches(e.skill)))

def healed(*, filter=None, actor=None, target=None, direct=True):
    def condition(s,e):
        return ((not direct or e.direct)
                and (actor is None or e.actor is (s.source if actor is SELF else s.holder))
                and (target is None or e.target is (s.source if target is SELF else s.holder))
                and (filter is None or e.skill is not None and filter.matches(e.skill)))
    return Trigger(EventKind.HEAL_RESOLVED, condition)

def hp_below(threshold, *, inclusive=True):
    def below(s,e):
        ratio = (e.hp_after/e.max_hp if e.hp_after is not None else s.holder.hp/s.holder.max_hp)
        return ratio <= threshold if inclusive else ratio < threshold
    return (Trigger(EventKind.HP_CHANGED, lambda s,e: e.target is s.holder and below(s,e)),
            Trigger(EventKind.APPLY, lambda s,e: e.status_uid == s.uid and below(s,e)))

def remove(id=None, target=HOLDER, *, own=True):
    def effect(ctx):
        for inst in ctx.statuses(id, target, own=own):
            ctx.discard(inst)
    return effect

def settle(id, target=SELF):
    def effect(ctx):
        for inst in ctx.statuses(id, target):
            ctx.release(inst)
    return effect

def bind_link(key, target=SELECTED):
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.source.links[key] = actor.id
    return effect

outgoing = partial(HealingModifier, Direction.OUTGOING)
incoming = partial(HealingModifier, Direction.INCOMING)
mitigation = Mitigation

def buff(id, duration, *modifiers, target=SELF, stacks=0, **kwargs):
    return apply(status(id, duration, modifiers=modifiers, stacks=stacks, **kwargs), target)

def mit(id, duration, multiplier, target=SELF, *, damage_type=None, **kwargs):
    return buff(id, duration, mitigation(multiplier, damage_type), target=target, **kwargs)

def hot(id, potency, duration, target=SELECTED, *, snapshot=Snapshot.BOTH,
        magic=None, modifiers=(), **kwargs):
    return apply(status(id, duration, rules=(on(tick(), heal(potency, HOLDER,
                         magic=magic)),),
                        modifiers=modifiers, snapshot=snapshot, snapshot_magic=magic,
                        **kwargs), target)

def ground_hot(id, potency, duration, modifier):
    # Initial pulse heals before granting its own aura; later pulses use live incoming buffs.
    aura = status(f"{id}_aura",5,modifiers=(modifier,))
    effects = (heal(potency,HOLDER),apply(aura,HOLDER))
    def pulse(ctx):
        if ctx.now > ctx.status.applied_at:
            ctx.execute(*effects)
    field = status(id,duration,snapshot=Snapshot.SOURCE,rules=(on(tick(),pulse),))
    initial = (heal(potency,PARTY),apply(field,PARTY),apply(aura,PARTY))
    def effect(ctx):
        ctx.execute(*initial)
    return effect

def channel_hot(id, potency, duration, target=SELECTED, *, interval=3):
    return apply(status(id, duration, interval_ms=ms(interval),
                        rules=(on(channel_tick(), heal(potency, HOLDER)),)), target)

def delayed(id, potency, duration, target=SELECTED, *, threshold=None, inclusive=True,
            effects=()):
    triggers = (expire(),) + (() if threshold is None else hp_below(
        threshold, inclusive=inclusive))
    return apply(status(id, duration, rules=(on(triggers, heal(potency, HOLDER),
                         *effects, remove(), once=True),), snapshot=Snapshot.BOTH), target)

def barrier(id, value, duration, target=SELECTED, *, rules=(), **kwargs):
    return apply(status(id, duration, barrier=value, rules=rules, **kwargs), target)

def stacked_barrier(id, potency, final_potency, duration, target=SELECTED):
    # The stack window and each individual shield have independent lifetimes.
    counter = status(f"{id}_stacks", duration, stacks=5, snapshot=Snapshot.BOTH,
                     rules=(on(expire(), heal(per_stack(final_potency), HOLDER)),))
    def refill(ctx):
        if (stacks := ctx.find(counter.id)) and stacks.stacks:
            stacks.stacks -= 1
            ctx.apply(shield, barrier_override=ctx.status.original_barrier)
    shield = status(id, duration, barrier=potency, rules=(on(broken(), refill),))
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.apply(counter, actor)
            ctx.apply(shield, actor)
    return effect

# Formulas run only when needed; no special amount types in the engine.
def full_hp():
    return lambda ctx,a: (0, a.max_hp-a.hp)

def per_stack(potency):
    return lambda ctx,a: (potency*ctx.status.stacks, 0)

def hp_scaled(minimum, maximum, threshold):
    return lambda ctx,a: (minimum+(maximum-minimum)*min(1,max(0,
                            (1-a.hp/a.max_hp)/(1-threshold))), 0)

def event_fraction(fraction, *, effective=False):
    return lambda ctx,a: (0, (ctx.event.effective if effective else ctx.event.amount or 0)*fraction)

def max_hp_fraction(fraction, *, source=False):
    return lambda ctx,a: (0, (ctx.source if source else a).max_hp*fraction)

def previous_heal_fraction(fraction, critical_only=False):
    def value(ctx,a):
        raw, critical = ctx.last_heals.get(a.id, (0, False))
        return 0, raw*fraction if critical or not critical_only else 0
    return value

def skill(job, key, name, category, *effects, aliases=(), tags=(), cost=None,
          pet=False, requires=None, forbids=(), transforms=(), heal_delay=.6):
    if heal_delay < 0:
        raise ValueError("Healing delay cannot be negative")
    if "attack" in tags and category is not ABILITY:
        tags = (*tags,"gcd")
    return SkillSpec(f"{job}.{key}", job, name, category, effects, frozenset(tags),
                     tuple(aliases), cost, pet, requires, tuple(forbids), tuple(transforms), ms(heal_delay))

def ability(job, key, name, *effects, **kwargs):
    return skill(job, key, name, ABILITY, *effects, **kwargs)

@dataclass(frozen=True, slots=True)
class SkillBook:
    """Job-bound declaration helpers; no mutable registry or runtime dispatch."""
    job: str

    def skill(self, name, category, *effects, key=None, **kwargs):
        if key is None:
            key = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")
        if not key:
            raise ValueError("A nonempty skill key is required")
        return skill(self.job, key, name, category, *effects, **kwargs)

    def ability(self, name, *effects, **kwargs):
        return self.skill(name, ABILITY, *effects, **kwargs)

    def spell(self, name, *effects, single=False, cost="gcd", tags=(), **kwargs):
        tags = ("healing_spell", *(("single_heal_spell",) if single else ()), *tags)
        return self.skill(name, SPELL, *effects, cost=cost, tags=tags, **kwargs)

    def handler(self, name, category=ABILITY, **kwargs):
        return partial(self.skill, name, category, **kwargs)
