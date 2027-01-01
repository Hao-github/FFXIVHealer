# Legacy v2 behavior baseline

Run with Python 3.13:

    python -m pip install pandas pyecharts
    python -m unittest discover -s tests -v

These tests characterize the old engine before the DSL migration. They do not
claim that every legacy result matches the current game. Reuse equivalent
scenarios for the replacement engine; when an intentional mechanic correction
changes an expected result, document the reason, rather than weakening the test.
The two tests explicitly named `test_legacy_...` in the model suite record known
legacy shield bugs (reapplication and full depletion); they are not target
behaviors for the new engine. The DataFrame tests fix timer phases and use
a binary-exact 0.25-second step. Their purpose is deterministic comparison,
not validation of live server tick phases or timing precision.

No database, Streamlit UI, external encounter data or network access is needed
after installing the two dependencies.

The standalone DSL/Battle suites (`test_dsl.py`, `test_battle.py`,
`test_status_rules.py`) exercise the replacement engine without pandas or
pyecharts. Stage 4 adds status aggregates, ordered shield consumption, shared
effect settlement and event subscriptions. Actual job catalogs are migrated in
subsequent stages; these tests use synthetic declarations.

The replacement runtime is split into `engine/models.py` (state and aggregates),
`engine/context.py` (effect calculation), and `engine/battle.py` (settlement).
The DSL formulas live in `skills/dsl/formulas.py`. Constant periodic snapshots
feed both the noncritical totals and individual ticks; dynamic/ground effects
and critical outcomes are still evaluated independently at execution.
