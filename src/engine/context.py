"""Shared context for a cast or triggered rule: calculations, targets and prepared healing."""
from functools import partial

from src.skills.dsl.model import Direction, EventKind, Linked, Target


class EffectContext:
    """Execute one action's effects with shared targets and uncapped healing results."""
    def __init__(self, battle, source, selected, skill, params=None, status=None, event=None):
        self.battle, self.source, self.selected, self.skill = battle, source, selected, skill
        self.status, self.event = status, event
        self.holder = status.holder if status else selected
        self.params = params or {}
        self.hit_count = self.params.get("hits", 1) if status is None and "attack" in skill.tags else 0
        self.last_heals = {}
        self._spent = {}
        self.cost = skill.cost if skill else None
        self.critical = status.critical if status else self.params.get("critical")
        self.convert_barrier = False
        if status is None:
            for inst, idx, mod in source.cast_modifiers:
                if mod.action.matches(skill) and self._use(inst, idx, 1):
                    if mod.force_crit:
                        self.critical = True
                    if mod.free_cost:
                        self.cost = None
                    self.convert_barrier |= mod.convert_barrier
        self._delay = skill.heal_delay_ms if skill and event and event.kind not in (
            EventKind.TICK, EventKind.CHANNEL_TICK, EventKind.EXPIRE, EventKind.RELEASE) else 0
        self._pending_heals = []

    def targets(self, selector):
        """Resolve a relative Target or Linked selector to actors."""
        if selector is Target.PARTY:
            return self.battle.actors
        if selector is Target.SELF:
            actor = self.source
        elif selector is Target.SELECTED:
            actor = self.selected
        elif selector is Target.HOLDER:
            actor = self.holder
        elif isinstance(selector, Linked):
            actor = self.source.links.get(selector.key) if self.source else None
        else:
            raise KeyError(selector)
        return (actor,) if actor else ()

    def execute(self, *effects):
        """Run effects in declaration order within one shared context."""
        for effect in effects:
            effect(self)

    def apply(self, spec, actor=None, *, barrier_override=None, duration_override=None):
        """Bind a status to the caster; overrides support copying an existing shield."""
        return self.battle.apply(spec, actor or self.holder, self,
                                 barrier_override=barrier_override, duration_override=duration_override)

    def _use(self, inst, idx, count):
        token = inst.uid, idx
        if token not in self._spent:
            if inst.stacks < count:
                return False
            inst.stacks -= count
            self._spent[token] = inst
        return True

    def roll_critical(self):
        """Use a prescribed outcome or independently roll this heal."""
        if self.critical is not None:
            return self.critical
        return bool(self.battle.crit_rate and self.battle.crit_rng.random() < self.battle.crit_rate)

    def value(self, value, actor, *, category=None, tag=None, allow_crit=True):
        """Compute fixed HP and potency-derived HP using the same snapshot coefficient."""
        potency, fixed = value(self, actor) if callable(value) else (value, 0)
        critical = False
        if potency:
            factor = self.status.snapshot_factor if self.status else None
            if factor is None:
                factor = self.source.potency * self.source.healing_multiplier(
                    Direction.OUTGOING, self.skill, category=category, tag=tag, use=self._use)
                factor *= actor.healing_multiplier(Direction.INCOMING, self.skill,
                                                   category=category, tag=tag, use=self._use)
                if self.skill.pet:
                    factor *= self.source.pet_coefficient
            potency *= factor
            if allow_crit:
                critical = self.roll_critical()
                if critical:
                    potency *= self.source.crit_multiplier
        return max(0, int(potency + fixed)), critical

    def heal(self, value, actor=None, *, category=None, tag=None):
        """Prepare heals together; retain raw outcomes by target for derived effects."""
        targets = actor if isinstance(actor, tuple) else (actor or self.holder,)
        changes = []
        for target in targets:
            if target.hp <= 0:
                continue
            raw, critical = self.value(value, target, category=category, tag=tag)
            self.last_heals[target.id] = (raw, critical)
            changes.append((target, raw, None))
        if self._delay:
            self._pending_heals.extend(changes)
        else:
            self.battle.resolve_hp(changes, source=self.source, skill=self.skill,
                                   name=self.status.spec.id if self.status else "", direct=self.status is None)

    def finish(self):
        """Schedule prepared reactions and remove exhausted one-cast modifiers."""
        if self._pending_heals:
            self.battle.schedule(self.battle.now+self._delay,
                partial(self.battle.resolve_hp, self._pending_heals, source=self.source,
                        skill=self.skill, name=self.status.spec.id))
        for inst in self._spent.values():
            if inst.stacks == 0:
                self.battle.remove(inst)
