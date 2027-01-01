"""Definition-time builders for composable healing effects, triggers and formulas.
The builders compile ordinary callables; Combat invokes them without a DSL interpreter."""
import re
from dataclasses import dataclass
from functools import partial
from src.config import DEFAULT_HEAL_DELAY_MS
from .model import (ActionFilter, EventKind, Kind, Mitigation, Rule, SkillSpec,
                    Snapshot, StatusSpec, Target, Trigger)

def ms(seconds):
    """Convert external seconds to integer milliseconds."""
    return round(seconds * 1000)

def heal(value, target=Target.SELECTED, *, magic=None, tag=None):
    """Build a healing effect; value is potency or an Amount formula, magic overrides spell eligibility."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.heal(value, actor, magic=magic, tag=tag)
    return effect

def status(id, duration, *, stacks=0, rules=(), modifiers=(), barrier=None, **kwargs):
    """Build an immutable status definition; duration=None means no scheduled expiry."""
    return StatusSpec(id, None if duration is None else ms(duration), stacks,
                      tuple(rules), tuple(modifiers), barrier, **kwargs)

def apply(spec, target=Target.SELECTED):
    """Build a status application effect for the selected actors."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.apply(spec, actor)
    return effect

def on(trigger, *effects, cooldown=0, consume=0, once=False):
    """Build a rule; cooldown is seconds, consume is stacks and once permits one execution."""
    return Rule((trigger,) if isinstance(trigger, Trigger) else tuple(trigger),
                effects, ms(cooldown), consume, once)

def status_trigger(kind):
    """Match an event addressed to this exact runtime status instance."""
    return Trigger(kind, lambda inst, event: event.status_uid == inst.uid)

def received(*, hp_loss=False, reserved=False):
    """Match damage to the holder; hp_loss requires lost HP, reserved matches one-hit reservation."""
    return Trigger(EventKind.DAMAGE_RECEIVED, lambda s,e: e.target is s.holder
                   and e.hit and (not hp_loss or e.effective > 0)
                   and (not reserved or e.attack_id is not None and s.reserved == e.attack_id))

def action_filter(*, kind=None, ids=(), tags=()):
    """Restrict a skill by category, stable IDs or required semantic tags."""
    return ActionFilter(kind, frozenset(ids), frozenset(tags))

def action(*, filter=None, hit=False, landed=False):
    """Match the source's action; hit=True observes each hit, landed requires a hit."""
    return Trigger(EventKind.ACTION_HIT if hit else EventKind.ACTION_RESOLVED,
                   lambda s,e: e.actor is s.source and (not landed or e.hit)
                   and (filter is None or filter.matches(e.skill)))

def healed(*, filter=None, by_source=False, to_holder=False, direct=True):
    """Match heals by the status source and/or to its holder; flags are optional restrictions."""
    def condition(s,e):
        return ((not direct or e.direct)
                and (not by_source or e.actor is s.source)
                and (not to_holder or e.target is s.holder)
                and (filter is None or e.skill is not None and filter.matches(e.skill)))
    return Trigger(EventKind.HEAL_RESOLVED, condition)

def hp_below(threshold, *, inclusive=True):
    """Match the holder's HP threshold on HP change or initial status application."""
    def below(s,e):
        ratio = (e.hp_after/e.max_hp if e.hp_after is not None else s.holder.hp/s.holder.max_hp)
        return ratio <= threshold if inclusive else ratio < threshold
    return (Trigger(EventKind.HP_CHANGED, lambda s,e: e.target is s.holder and below(s,e)),
            Trigger(EventKind.APPLY, lambda s,e: e.status_uid == s.uid and below(s,e)))

def remove(id=None, target=Target.HOLDER):
    """Discard matching statuses without running expiry/release effects."""
    def effect(ctx):
        for inst in ctx.statuses(id, target):
            ctx.discard(inst)
    return effect

def settle(id, target=Target.SELF):
    """Release matching statuses and run their release effects."""
    def effect(ctx):
        for inst in ctx.statuses(id, target):
            ctx.release(inst)
    return effect

def bind_link(key, target=Target.SELECTED):
    """Remember the selected target under a named link on the source."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.source.links[key] = actor.id
    return effect

def buff(id, duration, *modifiers, target=Target.SELF, stacks=0, **kwargs):
    """Apply a status with modifiers and optional rule/stack metadata."""
    return apply(status(id, duration, modifiers=modifiers, stacks=stacks, **kwargs), target)

def mit(id, duration, multiplier, target=Target.SELF, *, damage_type=None, **kwargs):
    """Apply mitigation; multiplier is the fraction of incoming damage remaining."""
    return buff(id, duration, Mitigation(multiplier, damage_type), target=target, **kwargs)

def hot(id, potency, duration, target=Target.SELECTED, *, modifiers=(), **kwargs):
    """Periodic recovery on the shared HoT/DoT phase with source and target snapshots."""
    rule = on(status_trigger(EventKind.TICK), heal(potency, Target.HOLDER))
    return apply(status(id, duration, rules=(rule,), modifiers=modifiers,
                        snapshot=Snapshot.BOTH, **kwargs), target)

def ground_hot(id, potency, duration, modifier):
    # Initial pulse heals before granting its own aura; later pulses use live incoming buffs.
    """Heal on placement, then pulse on the shared phase and refresh a separate aura."""
    aura = status(f"{id}_aura",5,modifiers=(modifier,))
    effects = (heal(potency,Target.HOLDER),apply(aura,Target.HOLDER))
    def pulse(ctx):
        if ctx.battle.now > ctx.status.applied_at:
            ctx.execute(*effects)
    field = status(id, duration, snapshot=Snapshot.SOURCE,
                   rules=(on(status_trigger(EventKind.TICK), pulse),))
    initial = (heal(potency,Target.PARTY),apply(field,Target.PARTY),apply(aura,Target.PARTY))
    def effect(ctx):
        ctx.execute(*initial)
    return effect

def delayed(id, potency, duration, target=Target.SELECTED, *, threshold=None, inclusive=True):
    """Heal on expiry or an optional HP threshold, then consume the status."""
    triggers = (status_trigger(EventKind.EXPIRE),) + (() if threshold is None else hp_below(
        threshold, inclusive=inclusive))
    return apply(status(id, duration, rules=(on(triggers, heal(potency, Target.HOLDER),
                         remove(), once=True),), snapshot=Snapshot.BOTH), target)

def barrier(id, value, duration, target=Target.SELECTED, *, rules=(), **kwargs):
    """Apply a shield; value is potency or formula and barrier_group controls replacement."""
    return apply(status(id, duration, barrier=value, rules=rules, **kwargs), target)

# Formulas run only when needed; no special amount types in the engine.
def per_stack(potency):
    """Amount formula that scales potency by current status stacks."""
    return lambda ctx,a: (potency*ctx.status.stacks, 0)

def max_hp_fraction(fraction, *, source=False):
    """Use a fraction of source or target maximum HP as fixed HP."""
    return lambda ctx,a: (0, (ctx.source if source else a).max_hp*fraction)

def previous_heal_fraction(fraction, critical_only=False):
    """Use this effect context's uncapped previous heal for shield or follow-up formulas."""
    def value(ctx,a):
        raw, critical = ctx.last_heals.get(a.id, (0, False))
        return 0, raw*fraction if critical or not critical_only else 0
    return value

@dataclass(frozen=True, slots=True)
class SkillBook:
    """Job-bound declaration helpers; no mutable registry or runtime dispatch."""
    job: str

    def skill(self, name, category, *effects, key=None, aliases=(), tags=(), cost=None,
              pet=False, heal_delay=DEFAULT_HEAL_DELAY_MS/1000):
        """Build a job.key action; heal_delay is seconds, and key defaults to the English name."""
        if key is None:
            key = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")
        if not key:
            raise ValueError("A nonempty skill key is required")
        if heal_delay < 0:
            raise ValueError("Healing delay cannot be negative")
        return SkillSpec(f"{self.job}.{key}", self.job, name, category, effects,
                         frozenset(tags), tuple(aliases), cost, pet, ms(heal_delay))

    def ability(self, name, *effects, **kwargs):
        """Declare a job-bound ability."""
        return self.skill(name, Kind.ABILITY, *effects, **kwargs)

    def spell(self, name, *effects, single=False, cost="gcd", tags=(), **kwargs):
        """Declare a healing spell; single tags single-target heals and cost labels GCD expense."""
        tags = ("healing_spell", *(("single_heal_spell",) if single else ()), *tags)
        return self.skill(name, Kind.SPELL, *effects, cost=cost, tags=tags, **kwargs)

    def handler(self, name, category=Kind.ABILITY, **kwargs):
        """Decorator factory that turns a local effect function into a SkillSpec."""
        return partial(self.skill, name, category, **kwargs)
