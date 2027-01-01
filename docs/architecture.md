# Architecture

## 1. Module boundaries

The static skill catalog and mutable battle state are separate. A skill
definition is reused across casts and battles; a status instance belongs
to one actor in one battle. Arrows below identify the direction of data
or calls, not Python import cycles.

```mermaid
flowchart TB
    subgraph UI["Input / presentation (legacy)"]
        DB[("Database")]
        UI1["Streamlit / timeline editor"]
        DB <--> UI1
    end
    subgraph Static["Static definitions"]
        M["model.py<br/>SkillSpec · StatusSpec · Rule"]
        D["dsl.py<br/>Effect builders"]
        J["healers.py · tanks.py · dps.py<br/>Job declarations"]
        R["registry.py<br/>Catalog"]
        C["config/jobs.csv · combat.toml"]
        C --> R
        C --> M
        M --> D --> J --> R
    end
    subgraph Runtime["Runtime"]
        S["Simulation.py<br/>DataFrame adapter"]
        B["combat.py<br/>Battle · Actor · EffectContext"]
        S -->|"Schedule actions and damage"| B
        B -->|"Observer events"| S
    end
    subgraph Reports["Output"]
        O["Output.py<br/>HP / visible status snapshots"]
        E["evaluation.py<br/>Existing metrics"]
    end
    UI1 -->|"Role and encounter timelines"| S
    R -->|"Resolved SkillSpec / job defaults"| S
    M -->|"Definition types"| B
    C -->|"Combat defaults"| B
    S --> O
    S --> E
    O --> UI1
```

- **Model:** immutable definitions; never stores current HP, status stacks or time.
- **DSL:** constructs callables once when definitions are imported; no runtime
  parser, reflection, or job-specific dispatcher.
- **Configuration:** job defense/evaluation defaults live in `src/config/jobs.csv`; global combat defaults in `src/config/combat.toml`. Loaded once, outside the battle loop.
- **Catalog:** indexes stable IDs and aliases; consumes already resolved actions. Skill execution is independent of the catalog.
- **Combat:** sole owner of battle state and settlement; no input tables or charts.
- **Simulation:** translates legacy DataFrame inputs into battle events. It makes
  no decisions about individual skills.
- **Reports:** observe settlement results rather than affecting battle state.

## 2. Static definitions and runtime state

```mermaid
flowchart LR
    subgraph Definitions["Immutable definitions (shared)"]
        Skill["SkillSpec"]
        Status["StatusSpec"]
        Rule["Rule"]
        Trigger["Trigger"]
        Mod["Modifier"]
        Skill -->|"effects may apply"| Status
        Status -->|"rules"| Rule
        Rule -->|"triggers"| Trigger
        Status -->|"modifiers"| Mod
    end
    subgraph State["Mutable state (per Battle)"]
        Battle["Battle<br/>queue · instances · subscriptions"]
        Actor["Actor<br/>HP · statuses · links"]
        Inst["StatusInstance<br/>stacks · barrier · snapshots"]
        Context["EffectContext<br/>one cast / rule execution"]
        Battle --> Actor
        Actor --> Inst
        Battle --> Context
    end
    Status -->|"spec"| Inst
    Skill -->|"skill"| Context
    Inst -->|"optional active status"| Context
    Context -->|"apply / heal / remove"| Battle
```

A status has a stable definition ID, a unique runtime instance ID, a source
and a holder. The source casts the skill; the holder owns the status.
The selected actor is the explicit target of the original cast. A rule can
therefore target self, selected actor, holder, party or a linked
actor without knowing any job names.

## 3. Discrete event loop

```mermaid
flowchart TD
    Input["Schedule actions / boss prepare / periodic ticks"] --> Q["Heap ordered by time, priority, sequence"]
    Q --> Pop["Pop next event within horizon"]
    Pop --> Exec["Execute callback<br/>cast, impact, tick or expiry"]
    Exec --> State["Update HP / shield / status"]
    State --> Emit["Publish CombatEvent"]
    Emit --> Listen["Queue matching status subscriptions"]
    Emit --> Report["Optional log / observer"]
    Listen --> Drain["Drain reactions in registration order"]
    Drain -->|"Effects may schedule future work"| Q
    Drain -->|"Next event"| Pop
    Pop -->|"Horizon reached"| End["Return battle state / report"]
```

The periodic schedule uses separate random phases for shared HoT/DoT and for
each actor's natural HP recovery. Actor and status state persist across
successive calls to `run`. See [settlement rules](mechanics.md) for timing,
priority and accuracy assumptions.

## 4. Damage and reactive healing

```mermaid
sequenceDiagram
    participant Q as Event heap
    participant B as Battle
    participant A as Actors
    participant R as Status rules
    Q->>B: Boss prepare at t
    B->>A: Snapshot mitigation, reserve eligible next-hit effects
    B->>Q: Schedule packet at t + delay
    Q->>B: Impact
    B->>A: Consume shields and update all affected HP
    B->>R: Dispatch damage / HP changes and shield break rules
    R->>B: Evaluate raw triggered healing, consume stacks
    B->>Q: Schedule healing at trigger time + heal_delay
    Q->>B: Healing lands
    B->>A: Cap actual recovery at current maximum HP
```

One AOE batch updates every target before reactive party recovery. DoTs follow
the shared tick phase and the defined per-target processing order.

## 5. Full reporting and lightweight preview

```mermaid
flowchart LR
    Inputs["Edited timeline"] --> B["Fresh Battle<br/>same rules and fixed seed"]
    B --> Dispatch["Internal subscriptions<br/>always active"]
    B --> Full["Default: event log + observer"]
    B --> Preview["Preview: HP observer only<br/>record_events=False"]
    Full --> Snap["Detailed reports"]
    Preview --> HP["Compact HP curve"]
```

Only observation and recording change in preview mode. It is not a second
approximate simulator. The current API is described in [usage](usage.md);
a new interactive frontend is not part of this refactor.

## 6. Where to change code

| Change | Layer |
|---|---|
| Job defense or evaluation potency; global combat defaults | `src/config/` |
| Potency, duration, target, existing trigger or modifier | Job declaration |
| New composition of existing mechanisms | Job-local effect; shared DSL helper only for reusable mechanics |
| New shared settlement rule not expressible in the DSL | Model / Combat, DSL and tests |
| New external input format or API | Adapter / Simulation |
| New chart, score, persistence or interactive view | Reporting / UI / database |

Avoid adding job names to Combat, reading mutable state from the catalog, or
introducing an abstraction solely for one skill when a small local effect
already expresses it.
