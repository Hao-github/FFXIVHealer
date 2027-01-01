"""Potency and fixed-HP formulas shared by skill declarations."""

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
