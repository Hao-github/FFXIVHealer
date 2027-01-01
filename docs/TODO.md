# TODO

## Simulation and timeline input

- Replace the legacy DataFrame/Excel-specific Simulation interface with a clear input contract.
- Validate and normalize the whole incoming timeline before invoking Battle. pandas or another
  tabular validation approach may be used for batch checks and corrections. Validate actor IDs,
  canonical skill IDs, target selection, parameters, actual skill replacements and relevant
  action prerequisites; stateful legality checks require timeline order and cannot all be
  expressed as independent row checks.
- Validate Fey Union channel duration at the input boundary, then remove its runtime
  diagnostic wrapper and collection if no other consumer remains.
- Preserve distinct spell, weaponskill and ability kinds; normalize recognized offensive inputs
  to GCD hit counts where appropriate. Do not model outgoing damage or damage-based lifesteal.
- Choose one explicit encounter horizon; remove the legacy fixed-step argument and redundant
  compatibility adapters during the redesign. No existing external consumer requires compatibility.
- Keep Battle focused on exact healing/mitigation settlement of validated, resolved actions.
  Maintain both full reporting and lightweight HP preview; do not create a second engine.

## Skill-specific landing delays

- Gather measured non-default healing landing delays and store only exceptions in a
  separate table keyed by stable skill ID (milliseconds). Load the table at catalog
  construction; unspecified skills inherit `default_heal_delay_ms` (currently 600 ms).
  Preserve explicit skill-level delay overrides and avoid changing event settlement.

## Combat-log validation

- Retest the last three shield consumption ranks against the current patch,
  using partial shield depletion rather than the order of simultaneous removal logs.
- Verify duplicate-job interactions: same-name mitigation and healing modifiers,
  Haima/Panhaima replacement and refill timing, and effects with target-specific
  ownership. Keep source-specific HoTs and existing shared mitigation exclusions
  distinct; do not make all statuses globally exclusive.

Database/API and the interactive timeline are later work. Existing skill-mechanism regression
and preview/full consistency tests should remain the baseline.
