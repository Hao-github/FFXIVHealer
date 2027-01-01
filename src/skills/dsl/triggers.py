"""Rule construction and event matching predicates."""
from . import ms
from .model import ActionFilter, EventKind, Rule, Trigger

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
    def changed(s,e):
        return e.target is s.holder and below(s,e)
    return (Trigger(EventKind.DAMAGE_RECEIVED, changed),
            Trigger(EventKind.HEAL_RESOLVED, lambda s,e: e.effective > 0 and changed(s,e)),
            Trigger(EventKind.HP_CHANGED, changed),
            Trigger(EventKind.APPLY, lambda s,e: e.status_uid == s.uid and below(s,e)))
