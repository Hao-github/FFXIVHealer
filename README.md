# FFXIVHealer V2 — healing DSL foundation

A timeline-based party survivability simulator. The original 2024 implementation
remains in the `main` branch and Git history. This branch replaces the per-job
skill methods and event-name conditionals with a single healing skill catalog.

## Layers

- `src/skills/model.py`: frozen, slotted definitions of action, status, effect,
  trigger, modifier and healing amounts.
- `src/skills/dsl.py`: small builders and definition-time decorator.
- `src/skills/{healers,tanks,dps}.py`: healing and relevant defensive mechanics,
  including small skill-local handlers for genuinely exceptional rules. These
  are the authoritative gameplay-effect definitions.
- `src/skills/action_metadata.py`: standard PvE action names, types and
  attack-event classification. Metadata-only actions can emit events but do
  not simulate enemy damage or all their other gameplay effects.
- `src/skills/registry.py`: IDs, aliases, job ownership and stat defaults.
- `src/engine/combat.py`: generic resolution, event dispatch, status instances,
  healing/shields, scheduling and shared server tick.
- `src/Simulation.py`: existing DataFrame timeline entry point, now using the
  registry exclusively. No skill-name reflection, no per-job event callback.

## Define a skill

```python
from src.skills.dsl import skill, heal, hot, ABILITY, SELF

Equilibrium = skill(
    "war", "equilibrium", "Equilibrium", ABILITY,
    heal(1200, SELF),
    hot("equilibrium", 200, 15, SELF),
)
```

Call `CATALOG.resolve("Warrior", "war.equilibrium")` or use the legacy alias
`"Equilibrium"`. Use `CATALOG.skills_for(job, modeled_only=True)` to discover
modeled skills; use `CATALOG.skills_for(job)` for event inputs as well. A
`SkillSpec` is never modified by a fight.

Ordinary HoT/DoT share one 3-second phase per battle. The scheduler jumps to
events instead of stepping every 0.01 s. Status expiry runs before normal
events at the same timestamp; ticks run after them. This is a deterministic
tie-breaking convention, not a claim about the server's exact ordering.
Ground HoT can snapshot its source while evaluating the recipient each tick.
Damage mitigation is snapshotted at raid preparation; shields are consumed
at impact. All time internally is integer milliseconds.

## Scope and assumptions (first implementation)

- Job references are from the official international PvE job guide (7.58):
  https://na.finalfantasyxiv.com/jobguide/battle/ . Job actions and role actions
  are indexed, including lower-level actions and relevant pet/card entries.
  Effects target the level-100 rules by default; lower-level action names can
  coexist in a timeline. Job-level progression and action upgrades are not
  automatically enforced.
- Healing and relevant shields/mitigation are modeled; attacks are event
  inputs, not a DPS model. The caller can provide landed hit count/actual damage
  and combo/success/critical flags via timeline kwargs. An attack event defaults
  to one landed hit if omitted. Crit is explicit or forced by the skill, not
  random; gear calculations/rounding and pet coefficients retain simplified
  legacy stat inputs. Resource budgets, proc RNG, cast timing, cooldowns,
  resurrection/death penalties, and positional/range checks are not implemented.
- All party members are assumed in range; dance partner makes an independent
  second Curing Waltz pulse. Fairy healing actions can be supplied explicitly,
  and Fey Union takes a chosen channel duration; automatic fairy AI, fairy
  gauge and movement cancellation are not modeled. Improvisation uses a
  chosen channel duration or an explicit finish input; its sustained aura is
  approximated as a party HoT.
- Lifesteal requires actual outgoing damage and an explicit coefficient in
  `Battle(..., lifesteal_fractions={"mnk.bloodbath": ...})` (or `Simulation`).
  The engine reports a diagnostic rather than silently inventing unsupported
  damage or coefficient values. This also applies to Life Surge and Energy Drain.
- Actual game snapshot timing, shield replacement priorities, fully absorbed
  hit triggers, post-mitigation Macrocosmos damage accumulation, healing echo
  eligibility and raw-versus-effective recovery thresholds require in-game
  validation. Default Essential Dignity scaling uses linear interpolation.
  Divine Caress is assumed to start its HoT when its barrier breaks or expires.
  Bulwark and passive defence retain deterministic legacy approximations.
- Legacy timelines accept the previous English method names/aliases. Chinese
  labels are optional translations via the existing database; the database is
  not the source of skill mechanics. The old `run(step)` signature remains,
  but the step is ignored. The legacy `src/models` class API is intentionally
  replaced by the new registry/engine. The old frontend and database schema
  are otherwise retained; UI/database integration is not a completed redesign.

## Test locally

Python 3.10+:

```sh
python -m pip install pandas
python -m unittest discover -s tests -v
```

The engine/catalog tests use the standard library; the integration tests use
pandas. The existing optional Streamlit app also needs streamlit, pyecharts,
sqlalchemy, psycopg2 and openpyxl plus a configured database.

Tests include registry/alias checks, execution smoke tests for every modeled
action, shared tick phase, event-triggering skills, snapshot/mitigation,
shield conversion/consumption, stacked barriers, delayed heals, linked
targets and legacy timeline integration.
