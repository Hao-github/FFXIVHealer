"""Self/party healing, triggered healing and defensive skills for DPS jobs."""
from .dsl import *

def ability(job,key,name,*effects,**kwargs):
    return skill(job,key,name,ABILITY,*effects,**kwargs)

def lifesteal(ctx):
    # The guide does not expose coefficients. Do not invent a damage formula.
    if ctx.event and ctx.event.amount is not None:
        fraction = ctx.battle.lifesteal_fractions.get(ctx.skill.id,.1)
        if fraction is not None:
            ctx.fixed(ctx.event.amount*fraction,ctx.source)
            return
    ctx.diagnostic("requires outgoing damage and a configured lifesteal fraction")

MELEE=("mnk","drg","nin","sam","rpr","vpr")
RANGED=("brd","mch","dnc")
CASTERS=("blm","smn","rdm","pct")
SHARED = tuple(ability(job,"second_wind","Second Wind",heal(800,SELF))
               for job in MELEE+RANGED) + tuple(ability(job,"feint","Feint",
        mit("feint_physical",15,.9,PARTY,damage_type="physical",source_independent=True),
        mit("feint_magic",15,.95,PARTY,damage_type="magic",source_independent=True))
        for job in MELEE
) + tuple(ability(job,"addle","Addle",
        mit("addle_magic",15,.9,PARTY,damage_type="magic",source_independent=True),
        mit("addle_physical",15,.95,PARTY,damage_type="physical",source_independent=True))
        for job in CASTERS)

def earth_reply(ctx):
    if not ctx.find("earths_rumination",ctx.source):
        return
    ctx.heal(500 if ctx.find("earths_resolve",ctx.source) else 300,ctx.source)
    for actor in ctx.targets(PARTY):
        if actor is not ctx.source:
            ctx.heal(500 if ctx.find("earths_resolve",ctx.source) else 300,actor)
    ctx.execute(remove("earths_rumination",SELF))

def dance_waltz(ctx):
    ctx.execute(heal(300,PARTY))
    # In the no-position model both centres cover the party independently.
    if ctx.targets(Linked("dance_partner")):
        ctx.execute(heal(300,PARTY))

def end_partner(ctx):
    ctx.source.links.pop("dance_partner",None)

def improvisation(ctx):
    requested=ctx.params.get("duration")
    duration=15 if requested is None else max(0,min(15,float(requested)))
    pulse = hot("improvisation",100,15,PARTY)
    ctx.execute(pulse)
    # Explicit duration denotes a planned finish. Another action cancels it.
    triggers = (release(),) if requested is None else (release(),expire())
    ctx.execute(apply(status("rising_rhythm",duration,interval_ms=3000,rules=(
        on(channel_tick(),pulse),
        on(triggers,improvised_barrier,once=True),
        on(Trigger(EventKind.ACTION_RESOLVED,lambda s,e: e.actor is s.source
                   and e.skill.id not in ("dnc.improvisation","dnc.improvised_finish")),remove(),once=True),
    )),SELF))

def improvised_barrier(ctx):
    stacks=min(4,(ctx.battle.now-ctx.status.applied_at)//3000)
    ratio=(.05,.06,.07,.08,.10)[stacks]
    ctx.execute(barrier("improvised_finish",max_hp_fraction(ratio),30,PARTY))

def improvised_finish(ctx):
    ctx.execute(settle("rising_rhythm"))

SKILLS = SHARED + (
    ability("mnk","mantra","Mantra",buff("mantra",15,incoming(1.1),target=PARTY)),
    ability("mnk","riddle_of_earth","Riddle of Earth",apply(status("riddle_of_earth",10,
        modifiers=(mitigation(.8),),rules=(on(received(),hot("earths_resolve",100,15,SELF),once=True),)),SELF),
        apply(status("earths_rumination",30),SELF)),
    ability("mnk","earths_reply","Earth's Reply",earth_reply),
    ability("drg","life_surge","Life Surge",apply(status("life_surge",5,rules=(
        on(action(filter=action_filter(kind=WEAPONSKILL),hit=True),lifesteal,remove(),once=True),)),SELF)),
    ability("nin","shade_shift","Shade Shift",barrier("shade_shift",max_hp_fraction(.2),20,SELF)),
    ability("sam","third_eye","Third Eye",apply(status("third_eye",4,
        modifiers=(mitigation(.9,next_hit=True),),rules=(on(received(attack_only=True),remove(),once=True),)),SELF)),
    ability("sam","tengentsu","Tengentsu",apply(status("tengentsu",4,
        modifiers=(mitigation(.9,next_hit=True),),rules=(on(received(attack_only=True),hot("tengentsus_foresight",200,9,SELF,
               modifiers=(mitigation(.9),)),remove(),once=True),)),SELF)),
    ability("rpr","arcane_crest","Arcane Crest",barrier("arcane_crest",max_hp_fraction(.1),5,SELF,
        rules=(on(broken(),hot("crest_of_time_returned",50,15,PARTY),once=True),))),
    ability("brd","natures_minne","Nature's Minne",buff("natures_minne",15,incoming(1.15),target=PARTY)),
    ability("brd","troubadour","Troubadour",mit("ranged_mit",15,.85,PARTY,source_independent=True),aliases=("Tactician",)),
    ability("mch","tactician","Tactician",mit("ranged_mit",15,.85,PARTY,source_independent=True)),
    ability("mch","dismantle","Dismantle",mit("dismantle",10,.9,PARTY)),
    ability("dnc","shield_samba","Shield Samba",mit("ranged_mit",15,.85,PARTY,source_independent=True),aliases=("Tactician",)),
    ability("dnc","closed_position","Closed Position",bind_link("dance_partner")),
    ability("dnc","ending","Ending",end_partner),
    ability("dnc","curing_waltz","Curing Waltz",dance_waltz),
    ability("dnc","improvisation","Improvisation",improvisation),
    ability("dnc","improvised_finish","Improvised Finish",improvised_finish,requires="rising_rhythm"),
    ability("blm","manaward","Manaward",barrier("manaward",max_hp_fraction(.3),20,SELF)),
    skill("smn","physick","Physick",SPELL,heal(400),tags=("healing_spell",)),
    ability("smn","everlasting_flight","Everlasting Flight",hot("everlasting_flight",100,21,PARTY),pet=True),
    ability("smn","rekindle","Rekindle",heal(400),apply(status("rekindle",30,rules=(
        on((expire(),*hp_below(.75,inclusive=False)),hot("rekindle_hot",200,15,HOLDER),remove(),once=True),)))),
    ability("smn","lux_solaris","Lux Solaris",heal(500,PARTY)),
    ability("smn","radiant_aegis","Radiant Aegis",barrier("radiant_aegis",max_hp_fraction(.2),30,SELF)),
    skill("rdm","vercure","Vercure",SPELL,heal(350),tags=("healing_spell",)),
    ability("rdm","magick_barrier","Magick Barrier",buff("magick_barrier",10,
        mitigation(.9,"magic"),incoming(1.05),target=PARTY)),
    skill("pct","star_prism","Star Prism",SPELL,heal(400,PARTY),tags=("attack",)),
    ability("pct","tempera_coat","Tempera Coat",barrier("tempera_coat",max_hp_fraction(.2),10,SELF)),
    ability("pct","tempera_grassa","Tempera Grassa",remove("tempera_coat",SELF),
        barrier("tempera_grassa",max_hp_fraction(.1),10,PARTY),requires="tempera_coat"),
)
