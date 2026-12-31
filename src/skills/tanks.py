"""Tank healing and defensive declarations. Combo success comes from the timeline."""
from dataclasses import replace
from .dsl import *

def ability(job,key,name,*effects,**kwargs):
    return skill(job,key,name,ABILITY,*effects,**kwargs)

def on_combo(*effects):
    def handler(ctx):
        if ctx.hit_count and ctx.params.get("combo",True):
            ctx.execute(*effects)
    return handler

def clemency(ctx):
    raw = ctx.heal(1000,ctx.selected)
    if ctx.selected is not ctx.source:
        ctx.fixed(raw*.5,ctx.source)

def intervention(ctx):
    bonus = ctx.find("rampart",ctx.source) or ctx.find("guardian",ctx.source) or ctx.find("sentinel",ctx.source)
    ctx.execute(mit("intervention",8,.8 if bonus else .9,SELECTED),
                mit("knights_resolve",4,.9,SELECTED),
                hot("knights_benediction",250,12,SELECTED))

PLD = (
    ability("pld","divine_veil","Divine Veil",heal(400,PARTY),
        barrier("divine_veil",max_hp_fraction(.1,source=True),30,PARTY)),
    skill("pld","clemency","Clemency",SPELL,clemency,tags=("healing_spell",)),
    ability("pld","holy_sheltron","Holy Sheltron",mit("holy_sheltron",8,.85),
        mit("knights_resolve",4,.85),hot("knights_benediction",250,12,SELF)),
    ability("pld","sheltron","Sheltron",mit("sheltron",6,.85)),
    ability("pld","intervention","Intervention",intervention),
    ability("pld","sentinel","Sentinel",mit("sentinel",15,.7),aliases=("Vengeance",)),
    ability("pld","guardian","Guardian",mit("guardian",15,.6),
        barrier("guardian_barrier",1000,15,SELF)),
    ability("pld","bulwark","Bulwark",mit("bulwark",10,.8)),
    ability("pld","passage_of_arms","Passage of Arms",mit("passage_of_arms",5,.85,PARTY)),
    ability("pld","hallowed_ground","Hallowed Ground",mit("hallowed_ground",10,0)),
) + tuple(skill("pld",key,name,SPELL,lambda ctx: ctx.heal(400,ctx.source,magic=False) if ctx.hit_count else None,tags=("attack",))
          for key,name in (("holy_spirit","Holy Spirit"),("holy_circle","Holy Circle"),
                           ("confiteor","Confiteor"),("blade_of_faith","Blade of Faith"),
                           ("blade_of_truth","Blade of Truth"),("blade_of_valor","Blade of Valor")))

def shake_it_off(ctx):
    n=0
    for id in ("thrill_of_battle","damnation","vengeance","bloodwhetting"):
        if inst := ctx.find(id,ctx.source):
            ctx.discard(inst)
            n+=1
    ctx.execute(barrier("shake_it_off",max_hp_fraction(.15+.02*n),30,PARTY),
                heal(300,PARTY),hot("shake_it_off_hot",100,15,PARTY))

def nascent_heal(ctx):
    raw=ctx.heal(400,ctx.source,magic=False)
    for actor in ctx.targets(Linked("nascent_flash")):
        if actor is not ctx.source:
            ctx.fixed(raw,actor)

WEAPON_HIT = action(filter=action_filter(kind=WEAPONSKILL,tags=("gcd",)),hit=True)
WAR = (
    skill("war","storms_path","Storm's Path",WEAPONSKILL,
          on_combo(heal(250,SELF,magic=False)),tags=("attack",)),
    ability("war","thrill_of_battle","Thrill of Battle",
        buff("thrill_of_battle",10,incoming(1.2),max_hp_ratio=.2),aliases=("TrillOfBattle",)),
    ability("war","equilibrium","Equilibrium",heal(1200,SELF),hot("equilibrium",200,15,SELF)),
    ability("war","shake_it_off","Shake It Off",shake_it_off),
    ability("war","raw_intuition","Raw Intuition",apply(status("raw_intuition",6,
        modifiers=(mitigation(.9),),rules=(on(WEAPON_HIT,heal(400,SELF)),)),SELF)),
    ability("war","bloodwhetting","Bloodwhetting",apply(status("bloodwhetting",8,
        modifiers=(mitigation(.9),),rules=(on(WEAPON_HIT,heal(400,SELF)),)),SELF),
        mit("stem_the_flow",4,.9),barrier("stem_the_tide",400,20,SELF)),
    ability("war","nascent_flash","Nascent Flash",bind_link("nascent_flash"),
        apply(status("nascent_flash",8,rules=(on(WEAPON_HIT,nascent_heal),)),SELF),
        mit("nascent_glint",8,.9,SELECTED),mit("stem_the_flow",4,.9,SELECTED),
        barrier("stem_the_tide",400,20,SELECTED)),
    ability("war","vengeance","Vengeance",mit("vengeance",15,.7)),
    ability("war","damnation","Damnation",apply(status("damnation",15,
        modifiers=(mitigation(.6),),
        rules=(on((received(),expire()),hot("primeval_impulse",300,15,SELF),once=True),)),SELF)),
    ability("war","holmgang","Holmgang",apply(status("holmgang",10,hp_floor=1),SELF)),
)

# Living Dead's survival constraint is a local status rule rather than an engine job check.
def walking_recovered(ctx):
    if ctx.status is None or ctx.event is None:
        return
    ctx.status.stored += ctx.event.amount or 0
    if ctx.status.stored >= ctx.holder.max_hp:
        remaining = max(0,(ctx.status.expires_at-ctx.battle.now)/1000)
        ctx.execute(apply(status("undead_rebirth",remaining,hp_floor=1),SELF),remove())

def abyssal_drain(ctx):
    for _ in range(ctx.hit_count):
        ctx.heal(500,ctx.source)

def walking_expired(ctx):
    ctx.battle.knock_out(ctx.holder)

WALKING_DEAD = status("walking_dead",10,hp_floor=1,rules=(
    on(action(filter=action_filter(kind=WEAPONSKILL),hit=True),heal(1500,SELF)),
    on(action(filter=action_filter(kind=SPELL,tags=("attack",)),hit=True),heal(1500,SELF)),
    on(healed(target=HOLDER,direct=False),walking_recovered),
    # direct=True filters secondary heals; direct=False means accept both.
    on(expire(),walking_expired),
))

def living_dead_trigger(ctx):
    ctx.execute(apply(WALKING_DEAD,SELF),remove())

DRK = (
    skill("drk","souleater","Souleater",WEAPONSKILL,on_combo(heal(300,SELF,magic=False)),tags=("attack",)),
    ability("drk","abyssal_drain","Abyssal Drain",abyssal_drain,tags=("attack",)),
    ability("drk","carve_and_spit","Carve and Spit",abyssal_drain,tags=("attack",)),
    ability("drk","living_dead","Living Dead",apply(status("living_dead",10,rules=(
        on(Trigger(EventKind.LETHAL,lambda s,e: e.target is s.holder),living_dead_trigger,once=True),)),SELF)),
    ability("drk","shadow_wall","Shadow Wall",mit("shadow_wall",15,.7),aliases=("Vengeance",)),
    ability("drk","shadowed_vigil","Shadowed Vigil",mit("shadowed_vigil",15,.6),
        delayed("vigilant",1200,20,SELF,threshold=.5,inclusive=False)),
    ability("drk","the_blackest_night","The Blackest Night",
            barrier("the_blackest_night",max_hp_fraction(.25),7)),
    ability("drk","oblation","Oblation",mit("oblation",10,.9,SELECTED)),
    ability("drk","dark_mind","Dark Mind",mit("dark_mind_magic",10,.8,damage_type="magic"),
            mit("dark_mind_physical",10,.9,damage_type="physical")),
    ability("drk","dark_missionary","Dark Missionary",
        mit("dark_missionary_magic",15,.9,PARTY,damage_type="magic"),
        mit("dark_missionary_physical",15,.95,PARTY,damage_type="physical")),
)

def copy_brutal(ctx):
    if ctx.selected is not ctx.source and (inst := ctx.find("brutal_shell",ctx.source)):
        if inst.barrier:
            ctx.battle.copy_barrier(ctx,inst,ctx.selected,30)

def superbolide(ctx):
    # Tooltip: reduces current HP by 50% of maximum HP.
    ctx.battle.set_hp(ctx.source,max(1,ctx.source.hp-ctx.source.max_hp//2))

GNB = (
    skill("gnb","brutal_shell","Brutal Shell",WEAPONSKILL,
        on_combo(heal(200,SELF,magic=False),
                 barrier("brutal_shell",previous_heal_fraction(1),30,SELF)),tags=("attack",)),
    ability("gnb","aurora","Aurora",hot("aurora",300,18)),
    ability("gnb","heart_of_stone","Heart of Stone",mit("heart_of_stone",7,.85,SELECTED),copy_brutal),
    ability("gnb","heart_of_corundum","Heart of Corundum",mit("heart_of_corundum",8,.85,SELECTED),
        mit("clarity_of_corundum",4,.85,SELECTED),copy_brutal,
        delayed("catharsis_of_corundum",900,20,threshold=.5)),
    ability("gnb","nebula","Nebula",mit("nebula",15,.7),aliases=("Vengeance",)),
    ability("gnb","great_nebula","Great Nebula",buff("great_nebula",15,mitigation(.6),max_hp_ratio=.2)),
    ability("gnb","superbolide","Superbolide",superbolide,mit("superbolide",10,0)),
    ability("gnb","camouflage","Camouflage",mit("camouflage",20,.9)),
    ability("gnb","heart_of_light","Heart of Light",
        mit("heart_of_light_magic",15,.9,PARTY,damage_type="magic"),
        mit("heart_of_light_physical",15,.95,PARTY,damage_type="physical")),
)

SHARED = tuple(
    entry
    for job in ("pld","war","drk","gnb")
    for entry in (
        ability(job,"rampart","Rampart",buff("rampart",20,mitigation(.8),incoming(1.15))),
        ability(job,"reprisal","Reprisal",mit("reprisal",15,.9,PARTY,source_independent=True)),
    )
)

LIMIT_BREAKS = tuple(
    ability(job,key,name,mit("tank_limit_break",duration,reduction,PARTY,
                            source_independent=True))
    for job,lb3 in (("pld","Last Bastion"),("war","Land Waker"),
                    ("drk","Dark Force"),("gnb","Gunmetal Soul"))
    for key,name,duration,reduction in (("shield_wall","Shield Wall",10,.8),
              ("stronghold","Stronghold",12,.6),("limit_break_3",lb3,8,.2))
)
SKILLS = PLD + WAR + DRK + GNB + SHARED + LIMIT_BREAKS
