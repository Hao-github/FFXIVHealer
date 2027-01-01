"""Tank healing, mitigation and invulnerability declarations plus local effects.
The timeline supplies combo success and landed hits; no rotation is calculated here."""
from .dsl import *

pld, war, drk, gnb = map(SkillBook, ("pld", "war", "drk", "gnb"))

def on_combo(*effects):
    """Run effects only when the timeline confirms a landed combo; combo defaults to true."""
    def handler(ctx):
        if ctx.hit_count and ctx.params.get("combo",True):
            ctx.execute(*effects)
    return handler

def clemency(ctx):
    """Heal the target and return half the uncapped amount to the caster when different."""
    raw = ctx.heal(1000,ctx.selected)
    if ctx.selected is not ctx.source:
        ctx.fixed(raw*.5,ctx.source)

def intervention(ctx):
    """Select mitigation strength from active defensive buffs and apply follow-ups."""
    bonus = any(ctx.find(id,ctx.source) for id in ("rampart","guardian","sentinel"))
    ctx.execute(mit("intervention",8,.8 if bonus else .9,SELECTED),
                mit("knights_resolve",4,.9,SELECTED),
                hot("knights_benediction",250,12,SELECTED))

PLD = (
    pld.ability("Divine Veil",heal(400,PARTY),
        barrier("divine_veil",max_hp_fraction(.1,source=True),30,PARTY)),
    pld.skill("Clemency",SPELL,clemency,tags=("healing_spell",)),
    pld.ability("Holy Sheltron",mit("holy_sheltron",8,.85),
        mit("knights_resolve",4,.85),hot("knights_benediction",250,12,SELF)),
    pld.ability("Sheltron",mit("sheltron",6,.85)),
    pld.ability("Intervention",intervention),
    pld.ability("Sentinel",mit("sentinel",15,.7),aliases=("Vengeance",)),
    pld.ability("Guardian",mit("guardian",15,.6),
        barrier("guardian_barrier",1000,15,SELF)),
    pld.ability("Bulwark",mit("bulwark",10,.8)),
    pld.ability("Passage of Arms",mit("passage_of_arms",5,.85,PARTY)),
    pld.ability("Hallowed Ground",mit("hallowed_ground",10,0)),
) + tuple(pld.skill(name,SPELL,lambda ctx: ctx.heal(400,ctx.source,magic=False) if ctx.hit_count else None,
                    tags=("attack",))
          for name in ("Holy Spirit","Holy Circle","Confiteor","Blade of Faith",
                       "Blade of Truth","Blade of Valor"))

def shake_it_off(ctx):
    """Consume eligible self buffs to increase the party shield, then heal and add HoT."""
    n=0
    for id in ("thrill_of_battle","damnation","vengeance","bloodwhetting"):
        if inst := ctx.find(id,ctx.source):
            ctx.discard(inst)
            n+=1
    ctx.execute(barrier("shake_it_off",max_hp_fraction(.15+.02*n),30,PARTY),
                heal(300,PARTY),hot("shake_it_off_hot",100,15,PARTY))

def nascent_heal(ctx):
    """Heal the source per hit and copy the amount to its linked partner."""
    raw=ctx.heal(400,ctx.source,magic=False)
    for actor in ctx.targets(Linked("nascent_flash")):
        if actor is not ctx.source:
            ctx.fixed(raw,actor)

WEAPON_HIT = action(filter=action_filter(kind=WEAPONSKILL,tags=("gcd",)),hit=True)
WAR = (
    war.skill("Storm's Path",WEAPONSKILL,
          on_combo(heal(250,SELF,magic=False)),tags=("attack",)),
    war.ability("Thrill of Battle",
        buff("thrill_of_battle",10,incoming(1.2),max_hp_ratio=.2),aliases=("TrillOfBattle",)),
    war.ability("Equilibrium",heal(1200,SELF),hot("equilibrium",200,15,SELF)),
    war.ability("Shake It Off",shake_it_off),
    war.ability("Raw Intuition",apply(status("raw_intuition",6,
        modifiers=(mitigation(.9),),rules=(on(WEAPON_HIT,heal(400,SELF)),)),SELF)),
    war.ability("Bloodwhetting",apply(status("bloodwhetting",8,
        modifiers=(mitigation(.9),),rules=(on(WEAPON_HIT,heal(400,SELF)),)),SELF),
        mit("stem_the_flow",4,.9),barrier("stem_the_tide",400,20,SELF)),
    war.ability("Nascent Flash",bind_link("nascent_flash"),
        apply(status("nascent_flash",8,rules=(on(WEAPON_HIT,nascent_heal),)),SELF),
        mit("nascent_glint",8,.9,SELECTED),mit("stem_the_flow",4,.9,SELECTED),
        barrier("stem_the_tide",400,20,SELECTED)),
    war.ability("Vengeance",mit("vengeance",15,.7)),
    war.ability("Damnation",apply(status("damnation",15,
        modifiers=(mitigation(.6),),
        rules=(on((received(),expire()),hot("primeval_impulse",300,15,SELF),once=True),)),SELF)),
    war.ability("Holmgang",apply(status("holmgang",10,hp_floor=1),SELF)),
)

# Living Dead's survival constraint is a local status rule rather than an engine job check.
def walking_recovered(ctx):
    """Accumulate healing toward the max-HP threshold, then transition to Undead Rebirth."""
    if ctx.status is None or ctx.event is None:
        return
    ctx.status.stored += ctx.event.amount or 0
    if ctx.status.stored >= ctx.holder.max_hp:
        remaining = max(0,(ctx.status.expires_at-ctx.now)/1000)
        ctx.execute(apply(status("undead_rebirth",remaining,hp_floor=1),SELF),remove())

def abyssal_drain(ctx):
    """Heal once for each landed hit provided by the action timeline."""
    for _ in range(ctx.hit_count):
        ctx.heal(500,ctx.source)

def walking_expired(ctx):
    """Resolve failed Walking Dead by knocking out the holder."""
    ctx.battle.knock_out(ctx.holder)

WALKING_DEAD = status("walking_dead",10,hp_floor=1,rules=(
    on(action(filter=action_filter(kind=WEAPONSKILL),hit=True),heal(1500,SELF)),
    on(action(filter=action_filter(kind=SPELL,tags=("attack",)),hit=True),heal(1500,SELF)),
    on(healed(target=HOLDER,direct=False),walking_recovered),
    # direct=True filters secondary heals; direct=False means accept both.
    on(expire(),walking_expired),
))

DRK = (
    drk.skill("Souleater",WEAPONSKILL,on_combo(heal(300,SELF,magic=False)),tags=("attack",)),
    drk.ability("Abyssal Drain",abyssal_drain,tags=("attack",)),
    drk.ability("Carve and Spit",abyssal_drain,tags=("attack",)),
    drk.ability("Living Dead",apply(status("living_dead",10,rules=(
        on(Trigger(EventKind.LETHAL,lambda s,e: e.target is s.holder),
           apply(WALKING_DEAD,SELF),remove(),once=True),)),SELF)),
    drk.ability("Shadow Wall",mit("shadow_wall",15,.7),aliases=("Vengeance",)),
    drk.ability("Shadowed Vigil",mit("shadowed_vigil",15,.6),
        delayed("vigilant",1200,20,SELF,threshold=.5,inclusive=False)),
    drk.ability("The Blackest Night",
            barrier("the_blackest_night",max_hp_fraction(.25),7)),
    drk.ability("Oblation",mit("oblation",10,.9,SELECTED)),
    drk.ability("Dark Mind",buff("dark_mind",10,mitigation(.8,"magic"),mitigation(.9,"physical"))),
    drk.ability("Dark Missionary",
        buff("dark_missionary",15,mitigation(.9,"magic"),mitigation(.95,"physical"),target=PARTY)),
)

def copy_brutal(ctx):
    """Copy a remaining Brutal Shell shield to the selected other actor."""
    if (ctx.selected is not ctx.source
            and (inst := ctx.find("brutal_shell",ctx.source)) and inst.barrier):
        ctx.battle.copy_barrier(ctx,inst,ctx.selected,30)

def superbolide(ctx):
    # Tooltip: reduces current HP by 50% of maximum HP.
    """Subtract half of maximum HP from current HP, preserving at least 1 HP."""
    ctx.battle.set_hp(ctx.source,max(1,ctx.source.hp-ctx.source.max_hp//2))

GNB = (
    gnb.skill("Brutal Shell",WEAPONSKILL,
        on_combo(heal(200,SELF,magic=False),
                 barrier("brutal_shell",previous_heal_fraction(1),30,SELF)),tags=("attack",)),
    gnb.ability("Aurora",hot("aurora",300,18)),
    gnb.ability("Heart of Stone",mit("heart_of_stone",7,.85,SELECTED),copy_brutal),
    gnb.ability("Heart of Corundum",mit("heart_of_corundum",8,.85,SELECTED),
        mit("clarity_of_corundum",4,.85,SELECTED),copy_brutal,
        delayed("catharsis_of_corundum",900,20,threshold=.5)),
    gnb.ability("Nebula",mit("nebula",15,.7),aliases=("Vengeance",)),
    gnb.ability("Great Nebula",buff("great_nebula",15,mitigation(.6),max_hp_ratio=.2)),
    gnb.ability("Superbolide",superbolide,mit("superbolide",10,0)),
    gnb.ability("Camouflage",mit("camouflage",20,.9)),
    gnb.ability("Heart of Light",
        buff("heart_of_light",15,mitigation(.9,"magic"),mitigation(.95,"physical"),target=PARTY)),
)

SHARED = tuple(
    entry
    for book in (pld,war,drk,gnb)
    for entry in (
        book.ability("Rampart",buff("rampart",20,mitigation(.8),incoming(1.15))),
        book.ability("Reprisal",mit("reprisal",15,.9,PARTY,source_independent=True)),
    )
)

LIMIT_BREAKS = tuple(
    book.ability(name,mit("tank_limit_break",duration,reduction,PARTY,
                          source_independent=True),key=key)
    for book,lb3 in ((pld,"Last Bastion"),(war,"Land Waker"),
                     (drk,"Dark Force"),(gnb,"Gunmetal Soul"))
    for name,duration,reduction,key in (("Shield Wall",10,.8,None),
              ("Stronghold",12,.6,None),(lb3,8,.2,"limit_break_3"))
)
SKILLS = PLD + WAR + DRK + GNB + SHARED + LIMIT_BREAKS
