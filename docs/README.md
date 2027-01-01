# Developer documentation

FFXIVHealer V2 simulates the evolution of party HP, shields and healing-related
statuses from an explicit encounter and action timeline. It is not a rotation
optimizer or a complete game simulator. Python 3.13 is the target runtime.

## Reading order

| Document | Read this to understand |
|---|---|
| [Architecture](architecture.md) | Module boundaries, data flow, event processing and extension points |
| [Skill DSL](skills.md) | How to read, add or update a job's skills |
| [Settlement and scope](mechanics.md) | Game assumptions, event ordering, snapshots and known approximations |
| [Usage and verification](usage.md) | Timeline input, output, interactive HP preview and tests |
| [TODO](TODO.md) | Planned input validation and adapter redesign |

## Source map

| File | Responsibility |
|---|---|
| [`src/skills/model.py`](../src/skills/model.py) | Immutable skill, status, trigger and modifier definitions |
| [`src/skills/dsl.py`](../src/skills/dsl.py) | Builders that compose effect callables; seconds to milliseconds |
| [`src/skills/healers.py`](../src/skills/healers.py) | WHM, SCH, AST and SGE declarations and exceptional mechanics |
| [`src/skills/tanks.py`](../src/skills/tanks.py) | Four tank jobs and shared defensive actions |
| [`src/skills/dps.py`](../src/skills/dps.py) | DPS healing, mitigation and related actions |
| [`src/skills/registry.py`](../src/skills/registry.py) | Job defaults, IDs, aliases and catalog lookups |
| [`src/engine/combat.py`](../src/engine/combat.py) | Mutable actors/statuses, effect context, event queue and settlement |
| [`src/Simulation.py`](../src/Simulation.py) | DataFrame adapter, scheduling and report collection |
| [`src/report/Output.py`](../src/report/Output.py) | Visible status and HP snapshots, legacy chart |
| [`src/report/evaluation.py`](../src/report/evaluation.py) | Existing cost, cooperation and death metrics; not redesigned |
| [`src/utils.py`](../src/utils.py) | Signed timeline timestamp parsing |
| [`main.py`](../main.py), [`src/st_components/`](../src/st_components/) | Legacy Streamlit UI and database integration |
| [`tests/`](../tests/) | Mechanism regression, catalog and adapter tests |
| [`benchmarks/preview.py`](../benchmarks/preview.py) | Reproducible synthetic interactive-preview benchmark |

The engine and catalog do not depend on pandas, Streamlit, SQLAlchemy or
the reporting layer. UI and database redesign is intentionally separate.
