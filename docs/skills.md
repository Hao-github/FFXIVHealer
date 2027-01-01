# Skill DSL

## Model and DSL

- `src/skills/model.py`: immutable SkillSpec, StatusSpec, Rule, Trigger,
  healing modifiers, mitigation and action modifiers.
- `src/skills/dsl.py`: definition-time Python builders; effects are callable,
  not interpreted through a second effect hierarchy. Common amounts are
  numbers; special amounts are local formulas returning potency and fixed HP.
- `src/skills/{healers,tanks,dps}.py`: healing, shields, mitigation,
  related actions and narrowly scoped exception handlers.
- `src/engine/combat.py`: events, damage packets, statuses, HP, shields and
  one shared server tick phase.
- `src/Simulation.py`: existing DataFrame timeline adapter.

```python
from src.skills.dsl import SkillBook, heal, hot, SELF
war = SkillBook("war")
equilibrium = war.ability("Equilibrium", heal(1200, SELF),
                          hot("equilibrium", 200, 15, SELF))
```

A SkillBook only binds the job and constructs immutable SkillSpec objects.
English names supply the default snake_case key; pass `key="existing_key"`
when renaming an existing action or when the stable ID differs (e.g. tank LB3).
`book.spell` declares a healing GCD, while `book.skill(name, SPELL, ...)` is the
general spell builder. `@book.handler(name)` constructs a skill from a custom
effect without using the Python function name. Registry tuples remain explicit.
The simulator targets Python 3.13.

No complete damage-action metadata table is maintained. Resolve named healing
actions with `CATALOG.resolve(job, name)`. For an offensive GCD, use
`CATALOG.resolve(job, "GCD")` (or the timeline name "GCD"). The job's attack
category is derived by the catalog; Sage's named relevant attacks are aliases
of two GCD inputs: Dosis/Dyskrasia (consume Eukrasia) and Phlegma/Toxikon
(preserve it). The generic Sage GCD follows Dosis behavior. Set `hits=0`, a nonnegative hit count, or a list of actual
outgoing damage amounts. One landed hit is the default; named healing spells
are not treated as offensive GCDs. Each successful weapon hit triggers
Bloodwhetting; Kardia triggers once per successful offensive spell GCD, not
per enemy. A generic GCD deliberately does not validate a rotation.

## Reading skill declarations

```python
# A 10-second self mitigation and an independent 15-second party HoT.
book.ability("Example", mit("example_mit", 10, .9),
             hot("example_hot", 100, 15, PARTY))
```

Builders accept seconds and convert durations into integer milliseconds.
`mitigation(.9)` means **90% of the original damage remains**, not 90%
damage reduction. Numeric healing values are potency, while formulas return
`(potency, fixed_hp)`; only the first component receives healing modifiers.
`magic` overrides whether a healing effect counts as a spell for modifiers.

| Building block | Meaning |
|---|---|
| `heal`, `barrier`, `buff`, `mit` | Direct recovery, shield or status |
| `hot`, `ground_hot`, `channel_hot` | Shared tick, ground aura or separate channel |
| `on(trigger, *effects)` | Status rule, optional cooldown/stack consumption |
| `action_filter` | Match action category, stable IDs or semantic tags |
| `delayed`, `stacked_barrier` | Threshold/expiry healing or independent shield refills |
| `remove`, `settle` | Discard without expiry effects or explicitly release with effects |

`Snapshot.LIVE` evaluates modifiers at settlement; `SOURCE` snapshots the
caster; `BOTH` snapshots source and target. Use independent visible statuses
where the game displays them separately; a single status may carry multiple
modifiers that share its lifetime. `source_independent=True` gives same-ID
statuses one slot per holder regardless of caster.

## Updating a skill

1. Locate the job's `SkillBook` declaration in the appropriate role file.
2. Preserve the stable key and aliases; change the relevant data/builder.
3. For an existing mechanic, prefer composing builders over adding a runtime
   branch. A truly special handler may be a small function accepting a
   single `EffectContext`; `@book.handler` turns it into a SkillSpec.
4. Add a regression test for timing, HP, shield or status behavior affected
   by the change. Run the complete suite.

Prerequisites, forbidden states and transformations are declarative fields
of SkillSpec. The registry explicitly catalogs the definitions rather than
discovering Python function names.
