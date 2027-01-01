# FFXIVHealer V2 — healing simulation

An event-driven party HP simulator, not a DPS rotation simulator. The original
handwritten implementation remains in main and Git history. Skill definitions
are independent of mutable battle state; the timeline and UI use the catalog.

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


## Interactive HP preview

The default Battle keeps its full event log and notifies its observer of every
emitted event, as before. For a drag preview, opt out of the log and observe
only HP changes, with the same battle rules and a fixed random seed:

```python
from src.engine.combat import Actor, Battle, EventKind

points = []
battle = Battle([Actor("H1", "whm", 100000, 100)], seed=42,
                natural_regen=True, record_events=False,
                observe_kinds=(EventKind.HP_CHANGED,),
                observer=lambda b, e: points.append(
                    (b.now, e.target.id, e.hp_after, e.max_hp)))
battle.schedule_damage(10, None, 50000)
battle.run(15)
```

Times in the resulting points are integer milliseconds. Include initial HP
from the actor configuration when drawing a curve. Use a fresh Battle for
each edited timeline; no checkpointing or reduced-precision simulation is
involved. `record_events` controls the log and `observe_kinds` filters the
observer only; neither disables internal subscriptions. CombatEvent is an
immutable NamedTuple, so use field attributes or `_asdict()` instead of
dataclass-specific introspection. The existing Simulation/Output interface
is unchanged.

Run `python -m benchmarks.preview` for a synthetic eight-player benchmark
with fixed phases; it prints median wall time and verifies that preview
and full-log HP points agree. Results are machine- and timeline-dependent.

## Settlement

Every battle samples one 3-second phase shared by ordinary HoT and DoT.
Natural HP regeneration independently samples one 3-second phase per actor
(1% of base HP per tick). Negative timeline times are accepted before running;
all phases are anchored to pull at 0 and continue across the countdown.
Asylum and Sacred Soil heal immediately on placement before granting their own
aura; subsequent shared ticks refresh its independent 5-second duration.
Temperance similarly grants its party mitigation immediately and refreshes it
for five seconds on each shared tick during its 20-second personal healing buff.
The aura lingers until five seconds after the last pulse, not a fixed extra
two seconds. An exactly coincident placement/tick counts once. Ground HoT
snapshots the source multiplier and uses live incoming healing modifiers.
Distinct visible statuses keep their own lifetimes and identities; hidden
components sharing a visible status and lifetime can use its modifiers.
DoTs are keyed by target and name; reapplication refreshes instead of stacking.
Only a DoT explicitly marked dispellable can be cleansed with Esuna.
Mitigation is snapshotted at raid preparation (next-hit mitigation reserved
once and bound to that damage packet); shields resolve at impact. Damage events retain raw_amount, reduced_pct
(remaining damage multiplier before shields) and reduced_value (absorbed HP).
One raid attack applies damage to all its
targets before reactive healing listeners run. HP-change events carry the
actual before/after HP and maximum HP at impact. Separate attacks tied at the
same timestamp still resolve in timeline order. Group DoTs keep per-target
tick ordering rather than introducing a second batch/synchronization model.

Triggered direct healing has a per-skill `heal_delay` (seconds, default 0.6).
For example, Bell damage at 10.0 s consumes its stack immediately and queues
healing for 10.6 s; the actual effective healing depends on HP at 10.6 s.
Raw healing is snapshotted when the reaction triggers, and an already queued
heal survives removal of its buff. This applies to damage/HP, hit/action,
heal and shield-break reactions, not to explicit resolved timeline actions,
expiry/release settlements or ordinary HoT/DoT ticks. Status application,
stack consumption and mitigation remain immediate. To see a pending heal
past the timeline end, use an explicit `run(until=...)`.

Status expiry precedes ordinary actions at the same time; ordinary global ticks
follow actions. Explicit channel ticks at their endpoint precede expiry.
This is a deterministic simulator convention, not a verified server tie-break.
Max HP is recomputed from base HP and active status multipliers.
Healing magic modifiers use the effect's magic override where specified.
HoT snapshots use the status snapshot policy; rare delayed calculations stay
in skill-local functions. Haima/Panhaima use a 15-second stack window and
independent 15-second shield lifetimes after each refill.

## Scope and known approximations

- PvE job guide baseline: 7.58 (https://na.finalfantasyxiv.com/jobguide/battle/).
  No full offensive catalog, Bloodbath, resurrection, healing LB3, full DPS
  rotation, global cooldown/resource enforcement, position or automatic fairy AI.
  Non-resurrection limit breaks can be input explicitly; gauge is not modeled.
- Timeline inputs are resolved actions; explicitly named Eukrasian spells can
  be recorded without the Eukrasia preparation action for backward compatibility.
  When preparation is recorded, ordinary Diagnosis/Prognosis are transformed.
  Seraphism's enhanced heals and Divine Grace/Suntouched/Tempera Coat followups
  are state-gated. Recast and charges remain out of scope.
- Range is assumed satisfied. Collective Unconscious and Improvisation use a
  supplied realized/planned channel duration, refresh their aura periodically,
  and cancel on other recorded actions. Movement requires explicit timeline
  input; no positional simulation. Fairy channel duration is supplied externally.
- Life Surge uses the actual first landed hit and a default 10% coefficient
  (The Balance DRG skills guide); Energy Drain requires actual damage and a
  configured coefficient. Bloodbath is intentionally excluded.
- No claim is made that all game snapshot timing, shield priority, damage
  transfer (Cover), physical block/parry, per-attack trigger eligibility or
  crit/rounding are fully reproduced. Shield replacement currently uses the
  strongest remaining value in an exclusive group; absorption follows
  application order with a stable tie-break. Fully absorbed nonzero hits
  count as landed; invulnerable zero damage does not. These are explicit
  approximations requiring combat-log validation. Liturgy of the Bell
  specifically requires actual HP loss. Physis II snapshots its own 10%
  incoming bonus (143 base potency per tick); the 15-second HoT and 15-second
  visible incoming-healing buff are distinct statuses. Rekindle retains the
  legacy pet coefficient, which is an approximation. Philosophia is intentionally a
  party heal of 150 potency on a completed spell, without an enemy-hit gate.
  A reserved next-hit proc requires the original status to remain active
  when its attack lands.
- Warden's Paean's ward, per-enemy debuff scope, damage transfer, automatic
  fairy summons and full cleansing of arbitrary boss statuses are not modeled.
  Defense factors and pet coefficients are simplified legacy inputs.
- No database/front-end redesign. Old English aliases remain for healing
  actions; unregistered offensive names should be replaced by GCD input.
  `run(step)` remains compatible but does not use fixed-step integration.

## Tests

```sh
python -m pip install pandas
python -m unittest discover -s tests -v
python -m compileall -q src main.py
```

Tests cover shared ticks, registry and aliases, per-skill smoke, damage batches
and threshold snapshots, GCD hit counts, one-hit mitigation, DoT refresh and
cleanse, max HP overlap, state-gated followups, action transformations,
channel interruption, shield consumption and independent refill lifetime,
reaction delays/override, absorbed Bell hits, negative countdowns, independent
regeneration phases, ground pulses and aura linger, damage breakdown, visible
status separation and DoT display in the legacy DataFrame entry point.
Actual game verification remains distinct from simulation regression tests.
