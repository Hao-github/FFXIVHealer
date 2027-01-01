"""Definition-time builders for composable healing effects, triggers and formulas.
The builders compile ordinary callables; Combat invokes them without a DSL interpreter."""
import re
from functools import partial
from .model import *

SELF, SELECTED, HOLDER, PARTY, EVENT_TARGET = (
    Target.SELF, Target.SELECTED, Target.HOLDER, Target.PARTY, Target.EVENT_TARGET
)
SPELL, ABILITY, WEAPONSKILL = Kind.SPELL, Kind.ABILITY, Kind.WEAPONSKILL

def ms(seconds):
    """Convert external seconds to integer milliseconds."""
    return round(seconds * 1000)

def heal(value, target=SELECTED, *, magic=None, tag=None):
    """Build a healing effect; value is potency or an Amount formula, magic overrides spell eligibility."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.heal(value, actor, magic=magic, tag=tag)
    return effect

def status(id, duration, *, stacks=0, rules=(), modifiers=(), barrier=None, **kwargs):
    """Build an immutable status definition; duration=None means no scheduled expiry."""
    return StatusSpec(id, None if duration is None else ms(duration), stacks,
                      tuple(rules), tuple(modifiers), barrier, **kwargs)

def apply(spec, target=SELECTED):
    """Build a status application effect for the selected actors."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.apply(spec, actor)
    return effect

def on(trigger, *effects, cooldown=0, consume=0, once=False):
    """Build a rule; cooldown is seconds, consume is stacks and once permits one execution."""
    return Rule((trigger,) if isinstance(trigger, Trigger) else tuple(trigger),
                effects, ms(cooldown), consume, once)

def local(kind):
    """Match an event addressed to this exact runtime status instance."""
    return Trigger(kind, lambda inst, event: event.status_uid == inst.uid)

tick = partial(local, EventKind.TICK)
channel_tick = partial(local, EventKind.CHANNEL_TICK)
expire = partial(local, EventKind.EXPIRE)
release = partial(local, EventKind.RELEASE)
broken = partial(local, EventKind.SHIELD_BROKEN)

def received(*, damage_type=None, hp_loss=False, reserved=False):
    """Match damage to the holder; hp_loss requires lost HP, reserved matches one-hit reservation."""
    return Trigger(EventKind.DAMAGE_RECEIVED, lambda s,e: e.target is s.holder
                   and e.hit and (not hp_loss or e.effective > 0)
                   and (not reserved or e.attack_id is not None and s.reserved == e.attack_id)
                   and (damage_type is None or damage_type == e.damage_type))

def action_filter(*, kind=None, ids=(), tags=()):
    """Restrict a skill by category, stable IDs or required semantic tags."""
    return ActionFilter(kind, frozenset(ids), frozenset(tags))

def action(*, filter=None, hit=False, landed=False):
    """Match the source's action; hit=True observes each hit, landed requires a hit."""
    return Trigger(EventKind.ACTION_HIT if hit else EventKind.ACTION_RESOLVED,
                   lambda s,e: e.actor is s.source and (not landed or e.hit)
                   and (filter is None or filter.matches(e.skill)))

def healed(*, filter=None, actor=None, target=None, direct=True):
    """Match healing events; direct=False accepts both direct and secondary recovery."""
    def condition(s,e):
        return ((not direct or e.direct)
                and (actor is None or e.actor is (s.source if actor is SELF else s.holder))
                and (target is None or e.target is (s.source if target is SELF else s.holder))
                and (filter is None or e.skill is not None and filter.matches(e.skill)))
    return Trigger(EventKind.HEAL_RESOLVED, condition)

def hp_below(threshold, *, inclusive=True):
    """Match the holder's HP threshold on HP change or initial status application."""
    def below(s,e):
        ratio = (e.hp_after/e.max_hp if e.hp_after is not None else s.holder.hp/s.holder.max_hp)
        return ratio <= threshold if inclusive else ratio < threshold
    return (Trigger(EventKind.HP_CHANGED, lambda s,e: e.target is s.holder and below(s,e)),
            Trigger(EventKind.APPLY, lambda s,e: e.status_uid == s.uid and below(s,e)))

def remove(id=None, target=HOLDER, *, own=True):
    """Discard matching statuses without running expiry/release effects."""
    def effect(ctx):
        for inst in ctx.statuses(id, target, own=own):
            ctx.discard(inst)
    return effect

def settle(id, target=SELF):
    """Release matching statuses and run their release effects."""
    def effect(ctx):
        for inst in ctx.statuses(id, target):
            ctx.release(inst)
    return effect

def bind_link(key, target=SELECTED):
    """Remember the selected target under a named link on the source."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.source.links[key] = actor.id
    return effect

outgoing = partial(HealingModifier, Direction.OUTGOING)
incoming = partial(HealingModifier, Direction.INCOMING)
mitigation = Mitigation

def buff(id, duration, *modifiers, target=SELF, stacks=0, **kwargs):
    """Apply a status with modifiers and optional rule/stack metadata."""
    return apply(status(id, duration, modifiers=modifiers, stacks=stacks, **kwargs), target)

def mit(id, duration, multiplier, target=SELF, *, damage_type=None, **kwargs):
    """Apply mitigation; multiplier is the fraction of incoming damage remaining."""
    return buff(id, duration, mitigation(multiplier, damage_type), target=target, **kwargs)

def hot(id, potency, duration, target=SELECTED, *, snapshot=Snapshot.BOTH,
        magic=None, modifiers=(), **kwargs):
    """Periodic recovery on the shared HoT/DoT phase with the selected snapshot policy."""
    return apply(status(id, duration, rules=(on(tick(), heal(potency, HOLDER,
                         magic=magic)),),
                        modifiers=modifiers, snapshot=snapshot, snapshot_magic=magic,
                        **kwargs), target)

def ground_hot(id, potency, duration, modifier):
    # Initial pulse heals before granting its own aura; later pulses use live incoming buffs.
    """Heal on placement, then pulse on the shared phase and refresh a separate aura."""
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
    """Periodic healing on a cast-relative channel interval rather than global ticks."""
    return apply(status(id, duration, interval_ms=ms(interval),
                        rules=(on(channel_tick(), heal(potency, HOLDER)),)), target)

def delayed(id, potency, duration, target=SELECTED, *, threshold=None, inclusive=True,
            effects=()):
    """Heal on expiry or an optional HP threshold, then consume the status."""
    triggers = (expire(),) + (() if threshold is None else hp_below(
        threshold, inclusive=inclusive))
    return apply(status(id, duration, rules=(on(triggers, heal(potency, HOLDER),
                         *effects, remove(), once=True),), snapshot=Snapshot.BOTH), target)

def barrier(id, value, duration, target=SELECTED, *, rules=(), **kwargs):
    """Apply a shield; value is potency or formula and group controls replacement."""
    return apply(status(id, duration, barrier=value, rules=rules, **kwargs), target)

def stacked_barrier(id, potency, final_potency, duration, target=SELECTED):
    # The stack window and each individual shield have independent lifetimes.
    """Keep the refill counter window separate from each shield's expiry."""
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
    """Amount formula for missing HP, independent of potency multipliers."""
    return lambda ctx,a: (0, a.max_hp-a.hp)

def per_stack(potency):
    """Amount formula that scales potency by current status stacks."""
    return lambda ctx,a: (potency*ctx.status.stacks, 0)

def hp_scaled(minimum, maximum, threshold):
    """Interpolate potency as HP falls, capped at the threshold."""
    return lambda ctx,a: (minimum+(maximum-minimum)*min(1,max(0,
                            (1-a.hp/a.max_hp)/(1-threshold))), 0)

def event_fraction(fraction, *, effective=False):
    """Use a fraction of the triggering amount or effective HP change as fixed HP."""
    return lambda ctx,a: (0, (ctx.event.effective if effective else ctx.event.amount or 0)*fraction)

def max_hp_fraction(fraction, *, source=False):
    """Use a fraction of source or target maximum HP as fixed HP."""
    return lambda ctx,a: (0, (ctx.source if source else a).max_hp*fraction)

def previous_heal_fraction(fraction, critical_only=False):
    """Use this effect context's uncapped previous heal for shield or follow-up formulas."""
    def value(ctx,a):
        raw, critical = ctx.last_heals.get(a.id, (0, False))
        return 0, raw*fraction if critical or not critical_only else 0
    return value

def skill(job, key, name, category, *effects, aliases=(), tags=(), cost=None,
          pet=False, requires=None, forbids=(), transforms=(), heal_delay=.6):
    """Build a stable job.key action; heal_delay is seconds for triggered direct recovery."""
    if heal_delay < 0:
        raise ValueError("Healing delay cannot be negative")
    if "attack" in tags and category is not ABILITY:
        tags = (*tags,"gcd")
    return SkillSpec(f"{job}.{key}", job, name, category, effects, frozenset(tags),
                     tuple(aliases), cost, pet, requires, tuple(forbids), tuple(transforms), ms(heal_delay))

def ability(job, key, name, *effects, **kwargs):
    """Convenience builder for an ability with an explicit stable key."""
    return skill(job, key, name, ABILITY, *effects, **kwargs)

@dataclass(frozen=True, slots=True)
class SkillBook:
    """Job-bound declaration helpers; no mutable registry or runtime dispatch."""
    job: str

    def skill(self, name, category, *effects, key=None, **kwargs):
        """Derive a default key from an English name, or preserve the explicit key."""
        if key is None:
            key = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")
        if not key:
            raise ValueError("A nonempty skill key is required")
        return skill(self.job, key, name, category, *effects, **kwargs)

    def ability(self, name, *effects, **kwargs):
        """Declare a job-bound ability."""
        return self.skill(name, ABILITY, *effects, **kwargs)

    def spell(self, name, *effects, single=False, cost="gcd", tags=(), **kwargs):
        """Declare a healing spell; single tags single-target heals and cost labels GCD expense."""
        tags = ("healing_spell", *(("single_heal_spell",) if single else ()), *tags)
        return self.skill(name, SPELL, *effects, cost=cost, tags=tags, **kwargs)

    def handler(self, name, category=ABILITY, **kwargs):
        """Decorator factory that turns a local effect function into a SkillSpec."""
        return partial(self.skill, name, category, **kwargs)
