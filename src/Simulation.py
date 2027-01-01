"""Existing timeline API backed exclusively by the V2 skill catalog and engine."""
import json

import pandas as pd

from .engine.combat import Actor, Battle, EventKind
from .skills import CATALOG
from .utils import str_to_timestamp
from .report.Output import Output
from .report.evaluation import Evaluation

def _present(value):
    return value is not None and (not pd.api.types.is_scalar(value) or not pd.isna(value))

def _time(value):
    return str_to_timestamp(value) if isinstance(value,str) else float(value)

def _options(value):
    if not _present(value) or value == "":
        return {}
    if isinstance(value,dict):
        return value.copy()
    result=json.loads(value)
    if not isinstance(result,dict):
        raise ValueError("Timeline kwargs must be a JSON object")
    return result

class Simulation:
    def __init__(self,player_df,*,seed=None,tick_phase=None,lifesteal_fractions=None):
        actors=[]
        for row in player_df.to_dict("records"):
            job=CATALOG.job(row["job"])
            actors.append(Actor(str(row["name"]),job.name,int(row["hp"]),float(row["potency"]),
                float(row.get("physical_defense",job.physical_defense)),
                float(row.get("magic_defense",job.magic_defense))))
        self.output=Output()
        self.evaluation=Evaluation()
        self.battle=Battle(actors,seed=seed,tick_phase=tick_phase,
                           observer=self._observe,lifesteal_fractions=lifesteal_fractions,
                           natural_regen=True)
        self.member=self.battle.actors
        self._end=None

    def _extend(self,time):
        self._end=time if self._end is None else max(self._end,time)

    def add_raid_timeline(self,raid_df):
        for row in raid_df.to_dict("records"):
            time=_time(row["prepare_time"])
            delay=float(row["delay"]) if _present(row.get("delay")) else 0
            if delay<0:
                raise ValueError("Damage delay cannot be negative")
            target=row.get("target")
            if not _present(target) or str(target).lower() in ("","party","all"):
                target=None
            elif target not in self.member:
                raise ValueError(f"Unknown raid target: {target}")
            extra=_options(row.get("extra_info"))
            if extra and extra.get("type")!="Dot":
                raise ValueError(f"Unsupported raid extra_info type: {extra.get('type')}")
            self.battle.schedule_raid_damage(time,delay,target,float(row["damage"]),
                                           ("physical" if row.get("type")=="physics" else row.get("type","magic")),
                                           row["name"],extra or None)
            self._extend(time+delay+(float(extra["duration"]) if extra else 0))
        return self

    def add_healing_timeline(self,healing_df):
        for row in healing_df.to_dict("records"):
            time=_time(row["time"])
            source=str(row["user"])
            target=row.get("target")
            target=str(target) if _present(target) and target!="" else source
            if source not in self.member or target not in self.member:
                raise ValueError(f"Unknown actor in healing timeline: {source}, {target}")
            skill=CATALOG.resolve(self.member[source].job,str(row["name"]))
            params=_options(row.get("kwargs"))
            params.update({key:row[key] for key in
                           ("duration","damage","hits","combo","success","critical","damage_type")
                           if _present(row.get(key))})
            self.battle.schedule_action(time,source,skill,target,**params)
            self._extend(time)
        return self

    def _observe(self,battle,event):
        self.evaluation.update(event,battle.now/1000)
        if event.kind is not EventKind.HP_CHANGED:
            self.output.add_snapshot(battle.now/1000,battle.actors,event,battle.dots)

    def run(self,step=None,*,until=None):
        """Compatibility: the old step parameter is accepted but no longer used."""
        end=self._end if until is None else until
        if end is not None:
            self.battle.run(end)
        return self.output,self.evaluation
