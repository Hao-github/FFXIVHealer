"""Load global simulation defaults once, independent of the working directory."""
from csv import DictReader
from pathlib import Path
import tomllib

CONFIG_DIR = Path(__file__).resolve().parent
with (CONFIG_DIR / "combat.toml").open("rb") as file:
    _combat = tomllib.load(file)

CRIT_MULTIPLIER = _combat["crit_multiplier"]
PET_COEFFICIENT = _combat["pet_coefficient"]
DEFAULT_HEAL_DELAY_MS = _combat["default_heal_delay_ms"]

# Lower consumption rank absorbs first; higher overwrite rank wins within a group.
with (CONFIG_DIR / "shields.csv").open(newline="") as file:
    _shields = list(DictReader(file))
SHIELD_PRIORITY = {r["status_id"]: int(r["consume_priority"]) for r in _shields}
SHIELD_OVERWRITE_PRIORITY = {r["status_id"]: int(r["overwrite_priority"]) for r in _shields}
