"""Read-only job and skill catalog; indexes stable IDs, aliases.
Upper layers resolve definitions here rather than encoding job-specific behavior."""
import csv
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
import re

from src.config import CONFIG_DIR
from .model import Kind, SkillSpec
from .dsl import skill
from .healers import SKILLS as HEALER_SKILLS
from .tanks import SKILLS as TANK_SKILLS
from .dps import SKILLS as DPS_SKILLS

@lru_cache(maxsize=4096)
def normalize(name):
    """Normalize English aliases; cache only pure string normalization."""
    return re.sub(r"[^a-z0-9]", "", name.lower())

@dataclass(frozen=True, slots=True)
class JobSpec:
    """Static job identity, role, defense defaults and evaluation potency costs."""
    id: str
    name: str
    role: str
    physical_defense: float
    magic_defense: float
    gcd_potency: int
    ether_potency: int

# Job-specific defaults are maintained in the configuration table.
with (CONFIG_DIR / "jobs.csv").open(encoding="utf-8", newline="") as file:
    JOBS = tuple(JobSpec(row["id"], row["name"], row["role"],
                         float(row["physical_defense"]), float(row["magic_defense"]),
                         int(row["gcd_potency"]), int(row["ether_potency"]))
                 for row in csv.DictReader(file))
_JOB_LOOKUP=MappingProxyType({**{normalize(key):j for j in JOBS for key in (j.id,j.name)},
                            "astrolian":next(j for j in JOBS if j.id=="ast")})

class Catalog:
    """Immutable lookup tables for job identity, skill IDs, aliases and generic GCDs."""
    def __init__(self):
        """Validate definitions and build skill lookups."""
        entries = {}
        aliases = {}
        for entry in HEALER_SKILLS + TANK_SKILLS + DPS_SKILLS:
            if entry.id in entries:
                raise ValueError(f"Duplicate skill ID {entry.id}")
            entries[entry.id]=entry
            for name in (entry.name,*entry.aliases):
                key=(entry.job,normalize(name))
                if key in aliases and aliases[key]!=entry.id:
                    raise ValueError(f"Duplicate alias: {entry.job}/{name}")
                aliases[key]=entry.id
        # Generic offensive GCDs are event inputs, not a full job-action catalog.
        self._gcd = {j.id: entries.get(f"{j.id}.attack_gcd") or skill(j.id,"attack_gcd","Attack GCD",
                             Kind.SPELL if j.role in ("healer","caster") else Kind.WEAPONSKILL,
                             tags=("attack",)) for j in JOBS}
        self.by_id=MappingProxyType(entries)
        self._aliases=MappingProxyType(aliases)

    def job(self,name):
        """Resolve a job ID or legacy name; reject unknown jobs."""
        try:
            return _JOB_LOOKUP[normalize(name)]
        except KeyError:
            raise ValueError(f"Unknown job: {name}") from None

    def resolve(self,job,name):
        """Resolve a stable skill ID/alias for the specified job, including the generic GCD."""
        job=self.job(job).id
        if entry := self.by_id.get(name):
            if entry.job != job:
                raise ValueError(f"{name} does not belong to {job}")
            return entry
        key = normalize(name)
        if key in ("gcd","attackgcd",normalize(f"{job}.attack_gcd")):
            return self._gcd[job]
        try:
            return self.by_id[self._aliases[job,key]]
        except KeyError:
            raise ValueError(f"Unknown skill {name!r} for {job}") from None

    def skills_for(self,job):
        """List registered actions for the job."""
        job_id=self.job(job).id
        return tuple(s for s in self.by_id.values() if s.job==job_id)

CATALOG=Catalog()
