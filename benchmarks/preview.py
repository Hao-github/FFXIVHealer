"""Synthetic eight-player HP-preview benchmark; run with python -m benchmarks.preview."""
from statistics import median
from time import perf_counter
import json

from src.engine.combat import Actor, Battle, EventKind
from src.skills import CATALOG

JOBS = ("whm","sge","war","pld","sam","drg","dnc","blm")


def simulate(duration, *, preview, heavy=False):
    """Build a repeatable encounter and serialize its observed HP points."""
    points = []
    def observe(b,e):
        if e.kind is EventKind.HP_CHANGED:
            points.append((b.now,e.target.id,e.hp_after))

    actors = [Actor(str(i),job.name,250000 if job.role == "tank" else 180000,
                    100,job.physical_defense,job.magic_defense)
              for i,job in enumerate(map(CATALOG.job,JOBS))]
    b = Battle(actors,seed=42,natural_regen=True,observer=observe,
               record_events=not preview,
               observe_kinds=(EventKind.HP_CHANGED,) if preview else None)

    def cast(t,i,name,target=None):
        if t <= duration:
            b.schedule_action(t,str(i),CATALOG.resolve(JOBS[i],name),
                              str(i if target is None else target))

    # Register boss inputs first, as in the synthetic benchmark used for review.
    for t in range(0,duration,15):
        if t+5.6 <= duration:
            dot = {"duration":9,"value":5000,"name":"bleed"} if heavy or t%60 == 0 else None
            b.schedule_raid_damage(t+5,.6,None,65000,dot=dot)
        if t+10.6 <= duration:
            b.schedule_raid_damage(t+10,.6,"2",80000)
        if heavy and t+12.6 <= duration:
            b.schedule_raid_damage(t+12,.6,None,30000)
    cast(-10,1,"Kardia",2)
    for t in range(0,duration,15):
        cast(t+6,0,"Afflatus Rapture")
        cast(t+7,1,"Ixochole")
        for period,offset,i,name in (
            (30,2,1,"Kerachole"),(45,8,0,"Assize"),
            (60,1,1,"Physis II"),(60,9,0,"Medica III"),
            (60,3,2,"Reprisal"),(60,8,2,"Bloodwhetting"),
            (90,2.1,0,"Asylum"),(90,3.1,2,"Shake It Off"),
            (90,4,3,"Divine Veil"),(90,3.2,1,"Panhaima"),
            (120,1,0,"Temperance"),(120,3,1,"Holos"),
        ):
            if t%period == 0:
                cast(t+offset,i,name)
        if heavy:
            cast(t+13,0,"Afflatus Rapture")
    for n in range(int(duration/2.5)):
        for i in (range(8) if heavy else (1,2)):
            cast(n*2.5+.1,i,"GCD")
    b.run(duration)
    return json.dumps(points,separators=(",",":")),len(b.events)


def main():
    """Compare median timings and assert identical HP payloads in both recording modes."""
    for duration,heavy in ((300,False),(480,False),(600,False),(900,False),(600,True)):
        expected,_ = simulate(duration,preview=False,heavy=heavy)
        for preview in (False,True):
            times = []
            for _ in range(11):
                start = perf_counter()
                payload,events = simulate(duration,preview=preview,heavy=heavy)
                times.append((perf_counter()-start)*1000)
                assert payload == expected
            print(f"{duration:3}s heavy={heavy} preview={preview}: "
                  f"{median(times):.1f} ms, {events} logged events, {len(payload)} bytes")


if __name__ == "__main__":
    main()
