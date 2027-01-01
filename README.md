# FFXIVHealer V2

An event-driven **FFXIV party healing and mitigation simulator**, targeting
Python 3.13. Given a boss damage timeline and a player action timeline, it
models party HP, shields, buffs, HoT/DoT and reaction delays. It is not a
full DPS rotation simulator.

## Documentation

- [Developer documentation and source map](docs/README.md)
- [Architecture and diagrams](docs/architecture.md)
- [Skill DSL and extension guide](docs/skills.md)
- [Settlement rules and known approximations](docs/mechanics.md)
- [Quick start, input format, interactive preview and tests](docs/usage.md)

## Quick start

```sh
python -m pip install pandas
python -m unittest discover -s tests -v
python -m benchmarks.preview
```

The core engine uses the Python standard library. pandas is only required
for the existing DataFrame adapter and its tests. The legacy Streamlit
UI additionally uses its existing database configuration and dependencies.

For an example encounter, see [usage](docs/usage.md). For introducing or
changing a skill, start with [the DSL guide](docs/skills.md). The detailed
timing assumptions, intentionally omitted mechanics and verification limits
are in [settlement and scope](docs/mechanics.md).

The original handwritten implementation remains in main and Git history.
