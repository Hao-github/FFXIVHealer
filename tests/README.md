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
