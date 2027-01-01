"""DPS healing, shields, mitigation and local triggered-healing effects; no DPS rotation."""
from .dsl import *

def lifesteal(ctx):
    # The guide does not expose coefficients. Do not invent a damage formula.
    """Use actual triggering hit damage and a configured/default coefficient."""
    if ctx.event and ctx.event.amount is not None:
        fraction = ctx.battle.lifesteal_fractions.get(ctx.skill.id,.1)
        if fraction is not None:
            ctx.fixed(ctx.event.amount*fraction,ctx.source)
            return
    ctx.diagnostic("requires outgoing damage and a configured lifesteal fraction")

MELEE=("mnk","drg","nin","sam","rpr","vpr")
RANGED=("brd","mch","dnc")
CASTERS=("blm","smn","rdm","pct")
mnk, drg, nin, sam, rpr = map(SkillBook, ("mnk", "drg", "nin", "sam", "rpr"))
brd, mch, dnc = map(SkillBook, RANGED)
blm, smn, rdm, pct = map(SkillBook, CASTERS)
SHARED = tuple(book.ability("Second Wind",heal(800,SELF))
               for book in map(SkillBook, MELEE+RANGED)) + tuple(book.ability("Feint",
        buff("feint",15,mitigation(.9,"physical"),mitigation(.95,"magic"),
             target=PARTY,source_independent=True))
        for book in map(SkillBook, MELEE)
) + tuple(book.ability("Addle",
        buff("addle",15,mitigation(.9,"magic"),mitigation(.95,"physical"),
             target=PARTY,source_independent=True))
        for book in map(SkillBook, CASTERS))

def earth_reply(ctx):
    """Consume Earth Rumination and heal based on the active resolve status."""
    if not ctx.find("earths_rumination",ctx.source):
        return
    potency = 500 if ctx.find("earths_resolve",ctx.source) else 300
    ctx.heal(potency,ctx.source)
    for actor in ctx.targets(PARTY):
        if actor is not ctx.source:
            ctx.heal(potency,actor)
    ctx.execute(remove("earths_rumination",SELF))

def dance_waltz(ctx):
    """Heal around the dancer and, if linked, the partner under the range assumption."""
    ctx.execute(heal(300,PARTY))
    # In the no-position model both centres cover the party independently.
    if ctx.targets(Linked("dance_partner")):
        ctx.execute(heal(300,PARTY))

def end_partner(ctx):
    """Clear the dance-partner link."""
    ctx.source.links.pop("dance_partner",None)

def improvisation(ctx):
    """Start periodic HoT refresh and channel state; duration controls planned release."""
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
    """Compute shield ratio from elapsed three-second rhythm stacks."""
    stacks=min(4,(ctx.now-ctx.status.applied_at)//3000)
    ratio=(.05,.06,.07,.08,.10)[stacks]
    ctx.execute(barrier("improvised_finish",max_hp_fraction(ratio),30,PARTY))

SKILLS = SHARED + (
    mnk.ability("Mantra",buff("mantra",15,incoming(1.1),target=PARTY)),
    mnk.ability("Riddle of Earth",apply(status("riddle_of_earth",10,
        modifiers=(mitigation(.8),),rules=(on(received(),hot("earths_resolve",100,15,SELF),once=True),)),SELF),
        apply(status("earths_rumination",30),SELF)),
    mnk.ability("Earth's Reply",earth_reply),
    drg.ability("Life Surge",apply(status("life_surge",5,rules=(
        on(action(filter=action_filter(kind=WEAPONSKILL),hit=True),lifesteal,remove(),once=True),)),SELF)),
    nin.ability("Shade Shift",barrier("shade_shift",max_hp_fraction(.2),20,SELF)),
    sam.ability("Third Eye",apply(status("third_eye",4,
        modifiers=(mitigation(.9,next_hit=True),),rules=(on(received(reserved=True),remove(),once=True),)),SELF)),
    sam.ability("Tengentsu",apply(status("tengentsu",4,
        modifiers=(mitigation(.9,next_hit=True),),rules=(on(received(reserved=True),hot("tengentsus_foresight",200,9,SELF,
               modifiers=(mitigation(.9),)),remove(),once=True),)),SELF)),
    rpr.ability("Arcane Crest",barrier("arcane_crest",max_hp_fraction(.1),5,SELF,
        rules=(on(broken(),hot("crest_of_time_returned",50,15,PARTY),once=True),))),
    brd.ability("Nature's Minne",buff("natures_minne",15,incoming(1.15),target=PARTY)),
    brd.ability("Troubadour",mit("ranged_mit",15,.85,PARTY,source_independent=True),aliases=("Tactician",)),
    mch.ability("Tactician",mit("ranged_mit",15,.85,PARTY,source_independent=True)),
    mch.ability("Dismantle",mit("dismantle",10,.9,PARTY)),
    dnc.ability("Shield Samba",mit("ranged_mit",15,.85,PARTY,source_independent=True),aliases=("Tactician",)),
    dnc.ability("Closed Position",bind_link("dance_partner")),
    dnc.ability("Ending",end_partner),
    dnc.ability("Curing Waltz",dance_waltz),
    dnc.ability("Improvisation",improvisation),
    dnc.ability("Improvised Finish",settle("rising_rhythm"),requires="rising_rhythm"),
    blm.ability("Manaward",barrier("manaward",max_hp_fraction(.3),20,SELF)),
    smn.skill("Physick",SPELL,heal(400),tags=("healing_spell",)),
    smn.ability("Everlasting Flight",hot("everlasting_flight",100,21,PARTY),pet=True),
    smn.ability("Rekindle",heal(400),apply(status("rekindle",30,rules=(
        on((expire(),*hp_below(.75,inclusive=False)),hot("rekindle_hot",200,15,HOLDER),remove(),once=True),))),pet=True),
    smn.ability("Lux Solaris",heal(500,PARTY)),
    smn.ability("Radiant Aegis",barrier("radiant_aegis",max_hp_fraction(.2),30,SELF)),
    rdm.skill("Vercure",SPELL,heal(350),tags=("healing_spell",)),
    rdm.ability("Magick Barrier",buff("magick_barrier",10,
        mitigation(.9,"magic"),incoming(1.05),target=PARTY)),
    pct.skill("Star Prism",SPELL,heal(400,PARTY),tags=("attack",)),
    pct.ability("Tempera Coat",barrier("tempera_coat",max_hp_fraction(.2),10,SELF)),
    pct.ability("Tempera Grassa",remove("tempera_coat",SELF),
        barrier("tempera_grassa",max_hp_fraction(.1),10,PARTY),requires="tempera_coat"),
)
