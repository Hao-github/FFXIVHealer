"""Load global simulation defaults once, independent of the working directory."""
from pathlib import Path
import tomllib

CONFIG_DIR = Path(__file__).resolve().parent
with (CONFIG_DIR / "combat.toml").open("rb") as file:
    _combat = tomllib.load(file)

CRIT_MULTIPLIER = _combat["crit_multiplier"]
PET_COEFFICIENT = _combat["pet_coefficient"]
NATURAL_REGEN_RATIO = _combat["natural_regen_ratio"]
HEAL_DELAY_MS = _combat["heal_delay_ms"]
