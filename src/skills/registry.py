"""Read-only job and skill catalog; indexes stable IDs, aliases and state transformations.
Upper layers resolve definitions here rather than encoding job-specific behavior."""
from dataclasses import dataclass, replace
from functools import lru_cache
from types import MappingProxyType
import re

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
    gcd_potency: int = 0
    ether_potency: int = 0

# Preserve the old simulator's effective defence factors as configurable defaults.
JOBS = (
    JobSpec("pld","Paladin","tank",.48,.48),
    JobSpec("war","Warrior","tank",.48,.48),
    JobSpec("drk","DarkKnight","tank",.48,.48),
    JobSpec("gnb","GunBreaker","tank",.48,.48),
    JobSpec("whm","WhiteMage","healer",.84,.73,310),
    JobSpec("sch","Scholar","healer",.84,.73,295,100),
    JobSpec("ast","Astrologian","healer",.84,.73,250),
    JobSpec("sge","Sage","healer",.84,.73,330),
    JobSpec("mnk","Monk","melee",.78,.78),
    JobSpec("drg","Dragoon","melee",.73,.78),
    JobSpec("nin","Ninja","melee",.78,.78),
    JobSpec("sam","Samurai","melee",.78,.78),
    JobSpec("rpr","Reaper","melee",.73,.78),
    JobSpec("vpr","Viper","melee",.78,.78),
    JobSpec("brd","Bard","ranged",.78,.78),
    JobSpec("mch","Machinist","ranged",.78,.78),
    JobSpec("dnc","Dancer","ranged",.78,.78),
    JobSpec("blm","BlackMage","caster",.84,.73),
    JobSpec("smn","Summoner","caster",.84,.73),
    JobSpec("rdm","RedMage","caster",.84,.73),
    JobSpec("pct","Pictomancer","caster",.84,.73),
)
_JOB_LOOKUP=MappingProxyType({**{normalize(key):j for j in JOBS for key in (j.id,j.name)},
                            "astrolian":next(j for j in JOBS if j.id=="ast")})

class Catalog:
    """Immutable lookup tables for job identity, skill IDs, aliases and generic GCDs."""
    def __init__(self):
        """Validate definitions and pre-resolve same-job state transformations."""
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
        for id, entry in tuple(entries.items()):
            if entry.transforms:
                replacements = tuple((prerequisite, entries[replacement])
                                     for prerequisite, replacement in entry.transforms)
                if any(s.job != entry.job or s.transforms for _, s in replacements):
                    raise ValueError(f"Invalid replacement for {id}")
                entries[id] = replace(entry, transforms=replacements)
        # Generic offensive GCDs are event inputs, not a full job-action catalog.
        self._gcd = {j.id: skill(j.id,"attack_gcd","Attack GCD",
                             Kind.SPELL if j.role in ("healer","caster") else Kind.WEAPONSKILL,
                             tags=("attack",)) for j in JOBS}
        self.by_id=MappingProxyType(entries)
        self._aliases=MappingProxyType(aliases)
        self._by_job=MappingProxyType({j.id:tuple(s for s in entries.values() if s.job==j.id)
                                      for j in JOBS})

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
            return self.by_id.get(f"{job}.attack_gcd",self._gcd[job])
        try:
            return self.by_id[self._aliases[job,key]]
        except KeyError:
            raise ValueError(f"Unknown skill {name!r} for {job}") from None

    def skills_for(self,job,*,modeled_only=False):
        """List registered actions; modeled_only excludes entries without effects."""
        skills=self._by_job[self.job(job).id]
        return tuple(s for s in skills if s.effects) if modeled_only else skills

CATALOG=Catalog()
