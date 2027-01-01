"""Job-bound skill declarations; no catalog or runtime dispatch."""
import re
from dataclasses import dataclass
from functools import partial

from src.config import DEFAULT_HEAL_DELAY_MS
from . import ms
from .model import Kind, SkillSpec

@dataclass(frozen=True, slots=True)
class SkillBook:
    """Job-bound declaration helpers; no mutable registry or runtime dispatch."""
    job: str

    def skill(self, name, category, *effects, key=None, aliases=(), tags=(), cost=None,
              pet=False, heal_delay=DEFAULT_HEAL_DELAY_MS/1000):
        """Build a job.key action; heal_delay is seconds, and key defaults to the English name."""
        if key is None:
            key = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")
        if not key:
            raise ValueError("A nonempty skill key is required")
        if heal_delay < 0:
            raise ValueError("Healing delay cannot be negative")
        return SkillSpec(f"{self.job}.{key}", self.job, name, category, effects,
                         frozenset(tags), tuple(aliases), cost, pet, ms(heal_delay))

    def ability(self, name, *effects, **kwargs):
        """Declare a job-bound ability."""
        return self.skill(name, Kind.ABILITY, *effects, **kwargs)

    def spell(self, name, *effects, single=False, cost="gcd", tags=(), **kwargs):
        """Declare a healing spell; single tags single-target heals and cost labels GCD expense."""
        tags = ("healing_spell", *(("single_heal_spell",) if single else ()), *tags)
        return self.skill(name, Kind.SPELL, *effects, cost=cost, tags=tags, **kwargs)

    def handler(self, name, category=Kind.ABILITY, **kwargs):
        """Decorator factory that turns a local effect function into a SkillSpec."""
        return partial(self.skill, name, category, **kwargs)
