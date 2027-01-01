# Usage and verification

## Run an encounter with Simulation

Use Python 3.13. The DataFrame adapter needs pandas; the engine and catalog
can also be imported without it.

```python
import pandas as pd
from src.Simulation import Simulation

players = pd.DataFrame([
    dict(name="H1", job="whm", hp=100000, potency=100),
    dict(name="T1", job="war", hp=150000, potency=100),
])
raid = pd.DataFrame([
    dict(prepare_time=10, delay=.6, name="AOE", damage=50000, type="magic"),
])
healing = pd.DataFrame([
    dict(time=10.8, user="H1", name="Medica III"),
])
output, evaluation = (Simulation(players, seed=42)
    .add_raid_timeline(raid)
    .add_healing_timeline(healing)
    .run(until=30))
```

### Timeline fields

| Input | Fields |
|---|---|
| Players | `name` (unique actor ID), `job`, `hp`, `potency`; optional `physical_defense`, `magic_defense` override catalog defaults |
| Raid | `prepare_time`, `name`, `damage`; optional `delay` (seconds), `target` (absent/party/all means party), `type` (magic/physical, legacy physics), `extra_info` |
| Healing | `time`, `user`, `name` (skill ID or alias); optional `target` (defaults to caster), `kwargs`, explicit dynamic parameters |

Times are seconds or signed `mm:ss.sss` strings relative to pull; for example
`-00:05.000`. Internally Battle uses integer milliseconds. Healing `potency`
is the actor's coefficient per potency point. Defense factors are remaining
damage multipliers. Edit `src/config/jobs.csv` for job defaults and evaluation
potency costs, or `src/config/combat.toml` for critical and pet coefficients and the default
reactive healing delay. Edit `src/config/shields.csv` for consumption and competing-shield\noverwrite priorities (see [mechanics](mechanics.md#shield-ordering-and-replacement)).\nRestart the process after editing
configuration; individual skill delay overrides and actor-level coefficients
remain supported by the engine.

`extra_info` is a JSON object or dict, e.g.
`{"type":"Dot","name":"bleed","duration":9,"value":2500}`.
DoT value is per tick, with mitigation snapshotted at preparation.
`kwargs` is a JSON object or dict; explicit nonempty `duration`, `hits`,
`combo`, `success`, `critical` columns override it. `hits` is a nonnegative
integer, not a list of damage amounts. These describe the realized cast.
The input must already be valid and use the actual resolved skill IDs or names.

By default `crit_rate=0.0` disables natural critical heals, while guaranteed
critical effects (such as Recitation) still apply. To simulate random
critical heals, pass e.g. `Simulation(players, seed=42, crit_rate=0.2)`
or `Battle(actors, seed=42, crit_rate=0.2)`; this uses a 20% probability
for eligible healing. The rate is a battle-wide input, not a claimed
character stat. A supplied timeline `critical=True/False` overrides
the natural roll, but does not override guaranteed critical effects.

`seed` makes both types of random phase and critical rolls reproducible.
The critical RNG stream is independent of the random phase stream.
`tick_phase` optionally
fixes the shared HoT/DoT phase in seconds (0 inclusive, 3 exclusive); actor
recovery phases are sampled separately. `run(until=...)` selects the horizon;
the default Simulation horizon is the latest input or damage/DoT endpoint,
not necessarily the last pending healing event.

The legacy Output contains snapshots of HP and visible statuses; Evaluation
retains its existing partial metrics. To inspect detailed combat events use
`simulation.battle.events` (milliseconds, Event). The existing Streamlit UI
is not redesigned; Excel and database integrations have their own dependencies
and configuration outside the core engine tests.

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
dataclass-specific introspection. The existing Simulation/Output reporting path remains available; see [TODO](TODO.md)
for the planned input validation and adapter redesign.

Run `python -m benchmarks.preview` for a synthetic eight-player benchmark
with fixed phases; it prints median wall time and verifies that preview
and full-log HP points agree. Results are machine- and timeline-dependent.

## Tests

```sh
python -m pip install pandas
python -m unittest discover -s tests -v
python -m compileall -q src main.py
```

Tests cover shared ticks, registry and aliases, per-skill smoke, damage batches
and threshold snapshots, GCD hit counts, one-hit mitigation, DoT refresh and
cleanse, max HP overlap, explicit resolved followups,
channel interruption, shield consumption and independent refill lifetime,
reaction delays/override, absorbed Bell hits, negative countdowns, independent
regeneration phases, ground pulses and aura linger, damage breakdown, visible
status separation and DoT display in the legacy DataFrame entry point.
Actual game verification remains distinct from simulation regression tests.
