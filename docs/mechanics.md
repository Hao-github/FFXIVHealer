# Settlement and scope

## Settlement

Every battle samples one 3-second phase shared by ordinary HoT and DoT.
Natural HP regeneration independently samples one 3-second phase per actor
(1% of base HP per tick, a fixed mechanic). Negative timeline times are accepted before running;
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

Triggered direct healing has a per-skill `heal_delay` (seconds, default 0.6
from `src/config/combat.toml`).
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

### Critical healing

`crit_rate=0.0` (default) suppresses natural critical healing for conservative
planning. A rate between zero and one enables independent rolls for each
eligible potency-based heal, including each AoE recipient and HoT tick.
The battle seed fixes a separate critical RNG stream without changing
the HoT/DoT and natural regeneration phases. Explicit action `critical`
flags override natural rolls; guaranteed critical effects take precedence.
Snapshot statuses retain forced/manual outcomes but otherwise roll when
their healing is calculated. Fixed-HP recovery and standalone shields do
not roll independently, and shields derived from a heal use its actual
uncapped result (including critical multiplier and healing modifiers).

Scholar's Galvanize and Catalyze both inherit healing-magic amplification.
Recitation does not affect or get consumed by Manifestation or Accession;
Manifestation can still naturally crit and generate Catalyze.
See the [Scholar job guide](https://na.finalfantasyxiv.com/jobguide/scholar/).

### Shield ordering and replacement

`src/config/shields.csv` is keyed by shield status ID rather than action ID.
Smaller consumption ranks absorb first, independently of cast order, source,
remaining value and duration. Normal and critical bonus shields are separate;
Consolation and Seraphic Veil grant the same status. Deployment copies the
remaining value and lifetime without changing the status's consumption rank.
Broken-shield listeners run after settlement of the whole incoming hit, so
a newly refilled Haima/Panhaima shield cannot absorb the same hit again.

Reapplications of the same shield retain the larger remaining amount, including
across sources. Different shields in the same `barrier_group` replace each other
by the higher overwrite rank, or the latest application if ranks match.
Eukrasian Diagnosis has overwrite precedence over Galvanize and Eukrasian
Prognosis; Galvanize and Eukrasian Prognosis replace each other regardless of
size. Catalyze and Differential Diagnosis are independent. Haima/Panhaima
keep separate visible stack and shield statuses; replacement of an accepted
shield also replaces its matching stack window.

The consumption table follows [7.31 field tests](https://jp.finalfantasyxiv.com/lodestone/character/34801907/blog/5607030/).
The last three ranks (Catalyze, Differential Diagnosis, Galvanize) conflict
with the [community wiki](https://ffxiv.consolegameswiki.com/wiki/Barrier);
the primary experiment explicitly verified Catalyze before Galvanize.
The overwrite rules follow [7.0 Sage testing/guide](https://ff14.17173.com/content/11032024/170412516.shtml?_platform=PC).
No later-patch comprehensive retest was found. Equal-ranked self-only shields
cannot coexist in the modeled party. Unknown custom shield IDs absorb last.
Same-hit refill timing and duplicate-Sage stack replacement remain simulation
conventions pending targeted verification.

## Scope and known approximations

- PvE job guide baseline: 7.58 (https://na.finalfantasyxiv.com/jobguide/battle/).
  No full offensive catalog, Bloodbath, resurrection, healing LB3, full DPS
  rotation, global cooldown/resource enforcement, position or automatic fairy AI.
  Non-resurrection limit breaks can be input explicitly; gauge is not modeled.
- Timeline inputs must be resolved, valid actions. Record Eukrasian Diagnosis,
  Manifestation and state-dependent followups by their actual names. Skill
  legality and action transformations belong in a future input-validation stage,
  not Combat. Recast and charges remain out of scope.
- Range is assumed satisfied. Collective Unconscious and Improvisation use a
  supplied realized/planned channel duration, refresh their aura periodically,
  and cancel on other recorded actions. Movement requires explicit timeline
  input; no positional simulation. Fairy channel duration is supplied externally.
- Energy Drain uses a fixed 33 healing potency approximation; no outgoing damage is simulated.
  Damage-based lifesteal from Life Surge and Bloodbath is excluded.
  GCD hit counts remain available for healing triggers.
- No claim is made that all game snapshot timing, damage transfer (Cover),
  physical block/parry, per-attack trigger eligibility or crit/rounding are
  fully reproduced. Fully absorbed nonzero hits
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
  Defense factors and pet coefficients are simplified legacy inputs, maintained in `src/config/`.
- No database/front-end redesign. Old English aliases remain for healing
  actions; unregistered offensive names should be replaced by GCD input.
  `run(step)` remains compatible but does not use fixed-step integration.
