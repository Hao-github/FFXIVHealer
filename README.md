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
from src.skills.dsl import skill, heal, hot, ABILITY, SELF
equilibrium = skill("war", "equilibrium", "Equilibrium", ABILITY,
                    heal(1200, SELF), hot("equilibrium", 200, 15, SELF))
```

No complete damage-action metadata table is maintained. Resolve named healing
actions with `CATALOG.resolve(job, name)`. For an offensive GCD, use
`CATALOG.resolve(job, "GCD")` (or the timeline name "GCD"). The job's attack
category is derived by the catalog; Sage's named relevant attacks are aliases
of its GCD input. Set `hits=0`, a nonnegative hit count, or a list of actual
outgoing damage amounts. One landed hit is the default; named healing spells
are not treated as offensive GCDs. Each successful weapon hit triggers
Bloodwhetting; Kardia triggers once per successful offensive spell GCD, not
per enemy. A generic GCD deliberately does not validate a rotation.

## Settlement

Every battle samples one 3-second phase shared by ordinary HoT and DoT.
DoTs are keyed by target and name; reapplication refreshes instead of stacking.
Only a DoT explicitly marked dispellable can be cleansed with Esuna.
Mitigation is snapshotted at raid preparation (next-hit mitigation reserved
once); shields resolve at impact. One raid attack applies damage to all its
targets before reactive healing listeners run. HP-change events carry the
actual before/after HP and maximum HP at impact. Separate attacks tied at the
same timestamp still resolve in timeline order.

Status expiry precedes ordinary actions at the same time; ordinary global ticks
follow actions. Explicit channel ticks at their endpoint precede expiry.
This is a deterministic simulator convention, not a verified server tie-break.
Max HP is recomputed from base HP and active status multipliers.
Healing magic modifiers use the effect's magic override where specified.
HoT snapshots use the status snapshot policy; rare delayed calculations stay
in skill-local functions.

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
  approximations requiring combat-log validation.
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
channel interruption, shield consumption and the legacy DataFrame entry point.
Actual game verification remains distinct from simulation regression tests.
