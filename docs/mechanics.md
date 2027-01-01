# Settlement and scope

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
