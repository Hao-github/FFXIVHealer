"""Healing/status effects, compiled to ordinary callables."""
from . import ms
from .model import EventKind, Mitigation, StatusSpec, Target
from .triggers import hp_below, on

def heal(value, target=Target.SELECTED, *, category=None, tag=None):
    """Build a healing effect; value is potency or an Amount formula, category overrides action eligibility."""
    def effect(ctx):
        ctx.heal(value, ctx.targets(target), category=category, tag=tag)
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

def remove(id=None, target=Target.HOLDER):
    """Discard matching statuses without running expiry/release effects."""
    def effect(ctx):
        if id is None:
            if ctx.status is not None:
                ctx.battle.remove(ctx.status)
            return
        for actor in ctx.targets(target):
            for key in ((id, ctx.source.id if ctx.source else None), (id, None)):
                if (inst := actor.statuses.get(key)) and (inst.source is ctx.source or inst.spec.source_independent):
                    ctx.battle.remove(inst)
    return effect

def cleanse(target=Target.SELECTED):
    """Remove the first dispellable status, irrespective of its effects."""
    def effect(ctx):
        for actor in ctx.targets(target):
            for inst in actor.statuses.values():
                if inst.spec.dispellable:
                    ctx.battle.remove(inst)
                    break
    return effect

def settle(id, target=Target.SELF):
    """Release matching statuses and run their release effects."""
    def effect(ctx):
        for actor in ctx.targets(target):
            inst = actor.statuses.get((id, ctx.source.id)) or actor.statuses.get((id, None))
            if inst:
                ctx.battle.remove(inst, EventKind.RELEASE)
    return effect

def bind_link(key, target=Target.SELECTED):
    """Remember the selected target under a named link on the source."""
    def effect(ctx):
        for actor in ctx.targets(target):
            ctx.source.links[key] = actor
    return effect

def buff(id, duration, *modifiers, target=Target.SELF, stacks=0, **kwargs):
    """Apply a status with modifiers and optional rule/stack metadata."""
    return apply(status(id, duration, modifiers=modifiers, stacks=stacks, **kwargs), target)

def mit(id, duration, multiplier, target=Target.SELF, *, damage_type=None, **kwargs):
    """Apply mitigation; multiplier is the fraction of incoming damage remaining."""
    return buff(id, duration, Mitigation(multiplier, damage_type), target=target, **kwargs)

def hot(id, potency, duration, target=Target.SELECTED, *, modifiers=(), **kwargs):
    """Periodic recovery: the definition and the prepared snapshot are the only value sources."""
    def pulse(ctx):
        inst = ctx.status
        if inst.tick_amount is None:
            ctx.heal(inst.spec.tick_value, inst.holder)
        else:
            raw = inst.tick_amount
            if raw and ctx.roll_critical():
                raw *= ctx.source.crit_multiplier
            ctx.battle.resolve_hp(((inst.holder, int(raw), None),),
                                  source=ctx.source, skill=ctx.skill, name=inst.spec.id)
    return apply(status(id, duration, rules=(on(EventKind.TICK, pulse),), modifiers=modifiers,
                        snapshot=True, periodic="heal", tick_value=potency, **kwargs), target)

def ground_hot(id, potency, duration, modifier):
    # Initial pulse heals before granting its own aura; later pulses use live modifiers.
    """Heal on placement, then pulse on the shared phase and refresh a separate aura."""
    aura = status(f"{id}_aura",5,modifiers=(modifier,))
    effects = (heal(potency,Target.HOLDER),apply(aura,Target.HOLDER))
    def pulse(ctx):
        if ctx.battle.now > ctx.status.applied_at:
            ctx.execute(*effects)
    field = status(id, duration, periodic="heal",
                   rules=(on(EventKind.TICK, pulse),))
    initial = (remove(aura.id, Target.PARTY), heal(potency,Target.PARTY),
               apply(field,Target.PARTY),apply(aura,Target.PARTY))
    def effect(ctx):
        ctx.execute(*initial)
    return effect

def delayed(id, potency, duration, target=Target.SELECTED, *, threshold=None, inclusive=True):
    """Heal on expiry or an optional HP threshold, then consume the status."""
    triggers = (EventKind.EXPIRE,) + (() if threshold is None else hp_below(
        threshold, inclusive=inclusive))
    return apply(status(id, duration, rules=(on(triggers, heal(potency, Target.HOLDER),
                         remove()),), snapshot=True), target)

def barrier(id, value, duration, target=Target.SELECTED, *, rules=(), **kwargs):
    """Apply a shield; value is potency or formula and barrier_group controls replacement."""
    return apply(status(id, duration, barrier=value, rules=rules, **kwargs), target)

def periodic_damage(value, duration_ms, name, dispellable=False):
    """Build a prepared status factory; the damage factor is fixed at packet preparation."""
    def prepare(factor):
        delta = max(0, value*factor)
        def pulse(ctx):
            ctx.battle.resolve_hp(((ctx.holder, ctx.status.tick_amount, value),), damage_type="dot", name=name)
        return StatusSpec(name, duration_ms, rules=(on(EventKind.TICK, pulse),),
                          source_independent=True, dispellable=dispellable, periodic="damage",
                          tick_value=-delta)
    return prepare
