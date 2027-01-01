"""Existing event-based evaluation using generic action metadata, not job-specific checks."""
from src.engine.combat import EventKind
from src.skills import CATALOG

class Evaluation:
    """Accumulate existing GCD cost, cooperation and death warnings; tolerance is reserved."""
    def __init__(self):
        self.gcd_cost=0.0
        self.cooperation=0
        self.tolerance=0
        self.warnings=[]

    def update(self,event,time):
        """Update relevant counters from the event; time is seconds relative to pull."""
        if event.kind is EventKind.ACTION_RESOLVED and event.actor and event.skill:
            job=CATALOG.job(event.actor.job)
            if time>0 and event.cost:
                potency={"gcd":job.gcd_potency,"ether":job.ether_potency}.get(event.cost,0)
                self.gcd_cost+=potency*event.actor.potency
            if job.role!="healer" and event.skill.effects:
                self.cooperation+=1
        if event.kind is EventKind.DAMAGE_RECEIVED and event.target and not event.target.alive:
            self.warning_danger(event.target,time)

    def warning_danger(self,player,time):
        """Record a death warning for the actor and timestamp."""
        self.warnings.append(f"{player.id}在{round(time,2)}死亡")
