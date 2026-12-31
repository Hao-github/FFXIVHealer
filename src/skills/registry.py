"""One catalog for all jobs. Upper layers work with IDs and aliases only."""
from dataclasses import dataclass, replace
from types import MappingProxyType
import re

from .model import Kind, SkillSpec
from .dsl import skill
from .healers import SKILLS as HEALER_SKILLS
from .tanks import SKILLS as TANK_SKILLS
from .dps import SKILLS as DPS_SKILLS
from .action_metadata import ACTION_METADATA

def normalize(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())

def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")

@dataclass(frozen=True, slots=True)
class JobSpec:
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
    def __init__(self):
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
        # Official action kinds and tags complement specific healing definitions.
        for job,rows in ACTION_METADATA.items():
            for name,kind,attack in rows:
                key=(job,normalize(name))
                if key in aliases:
                    entry=entries[aliases[key]]
                    if attack and "attack" not in entry.tags:
                        entries[entry.id]=replace(entry,tags=entry.tags|{"attack"})
                    continue
                entry=skill(job,slug(name),name,Kind(kind),event_only=True,
                            tags=("attack",) if attack else ())
                if entry.id in entries:
                    raise ValueError(f"Duplicate metadata ID: {entry.id}")
                entries[entry.id]=entry
                aliases[key]=entry.id
        self.by_id=MappingProxyType(entries)
        self._aliases=MappingProxyType(aliases)
        self._by_job=MappingProxyType({j.id:tuple(s for s in entries.values() if s.job==j.id)
                                      for j in JOBS})

    def job(self,name):
        try:
            return _JOB_LOOKUP[normalize(name)]
        except KeyError:
            raise ValueError(f"Unknown job: {name}") from None

    def resolve(self,job,name):
        job=self.job(job).id
        if name in self.by_id:
            entry=self.by_id[name]
            if entry.job != job:
                raise ValueError(f"{name} does not belong to {job}")
            return entry
        try:
            return self.by_id[self._aliases[job,normalize(name)]]
        except KeyError:
            raise ValueError(f"Unknown skill {name!r} for {job}") from None

    def skills_for(self,job,*,modeled_only=False):
        skills=self._by_job[self.job(job).id]
        return tuple(s for s in skills if s.effects) if modeled_only else skills

CATALOG=Catalog()
