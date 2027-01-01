"""Healing/defensive declarations and local exceptional effects for WHM, SCH, AST and SGE.
Explicit lower-level actions retain their own tooltip values; party range is assumed."""
from .dsl import *

whm, sch, ast, sge = map(SkillBook, ("whm", "sch", "ast", "sge"))

def shield_after(id, ratio, target=SELECTED, *, group=None, critical_only=False):
    """Build a 30-second shield from the uncapped previous heal, optionally crit-only."""
    return barrier(id, previous_heal_fraction(ratio, critical_only), 30, target,
                   barrier_group=group)

# White mage
def benediction_amount(ctx, actor):
    """Restore missing HP, not a potency-based heal."""
    return 0, actor.max_hp-actor.hp

BELL = status("bell", 20, stacks=5, rules=(
    on(received(hp_loss=True), heal(400, PARTY), cooldown=1, consume=1),
    on((expire(), release()), heal(per_stack(200), PARTY)),
))

@whm.handler("Liturgy of the Bell")
def bell_cast(ctx):
    """Place Bell if absent, otherwise release its remaining stacks."""
    if inst := ctx.find("bell",ctx.source):
        ctx.release(inst)
    else:
        ctx.apply(BELL, ctx.source)

CONFESSION = status("confession", 10, modifiers=(mitigation(.9),),
    rules=(on(healed(filter=action_filter(ids=(
        "whm.medica", "whm.medica_ii", "whm.medica_iii", "whm.cure_iii",
        "whm.afflatus_rapture")), actor=SELF, target=HOLDER),
        heal(200, HOLDER, magic=False)),))

TEMPERANCE_AURA = mit("temperance_mit",5,.9,PARTY)

WHM = (
    whm.spell("Cure", heal(500), single=True),
    whm.spell("Cure II", heal(800), single=True),
    whm.spell("Regen", hot("regen", 250, 18), single=True),
    whm.spell("Medica", heal(400, PARTY)),
    whm.spell("Cure III", heal(600, PARTY)),
    whm.spell("Medica II", heal(250, PARTY), hot("medica_ii",150,15,PARTY)),
    whm.spell("Medica III", heal(250, PARTY), hot("medica_iii",175,15,PARTY)),
    whm.spell("Afflatus Solace", heal(800), single=True, cost=None),
    whm.spell("Afflatus Rapture", heal(400,PARTY), cost=None),
    whm.ability("Benediction", heal(benediction_amount)),
    whm.ability("Tetragrammaton", heal(700)),
    whm.ability("Assize", heal(400,PARTY), tags=("attack",)),
    whm.ability("Asylum", ground_hot("asylum",100,24,incoming(1.1))),
    whm.ability("Plenary Indulgence", apply(CONFESSION,PARTY)),
    whm.ability("Temperance",
            buff("temperance",20,outgoing(1.2,action=action_filter(kind=SPELL)),
                 rules=(on(tick(),TEMPERANCE_AURA),)),
            TEMPERANCE_AURA, apply(status("divine_grace",30),SELF)),
    bell_cast,
    whm.ability("Close Bell", settle("bell"), aliases=("closeTheBell", "BellEnd")),
    whm.ability("Divine Benison", barrier("divine_benison",500,15)),
    whm.ability("Aquaveil", mit("aquaveil",8,.85,SELECTED)),
    whm.ability("Divine Caress",
        barrier("divine_caress",400,10,PARTY, rules=(
            on((expire(),broken()),hot("divine_aura",200,15,HOLDER),once=True),)),
        remove("divine_grace",SELF)),
)

# Scholar. A shield is computed from the uncapped healing amount, not effective HP.
RECITATION_ACTIONS = action_filter(ids=("sch.adloquium","sch.succor","sch.concitation",
    "sch.indomitability","sch.excogitation"))
ET_ACTIONS = action_filter(ids=("sch.adloquium","sch.succor","sch.concitation",
                                "sch.manifestation","sch.accession"))

def spread_galvanize(ctx):
    """Copy the selected Galvanize's remaining shield and duration to the party."""
    if (found := ctx.find("galvanize",ctx.selected)) and found.barrier:
        remaining = (found.expires_at-ctx.battle.now)/1000
        for actor in ctx.targets(PARTY):
            ctx.battle.copy_barrier(ctx,found,actor,remaining)

def fey_union(ctx):
    # The supplied channel length is intentional; the fairy gauge/AI is outside this pass.
    """Toggle the fairy channel using the realized duration supplied by the timeline."""
    existing = next(iter(ctx.statuses("fey_union",PARTY)),None)
    if existing:
        ctx.discard(existing)
        return
    duration = float(ctx.params.get("duration") or 0)
    if duration <= 0:
        ctx.diagnostic("Fey Union requires a positive duration (channel input)")
        return
    ctx.apply(status("fey_union",duration,rules=(on(channel_tick(),heal(300,HOLDER)),)),
              ctx.selected)

cancel_union = remove("fey_union",PARTY)

def fairy(name, *effects, **kwargs):
    """Declare a pet ability and cancel Fey Union."""
    return sch.ability(name,cancel_union,*effects,pet=True,**kwargs)

SCH = (
    sch.spell("Physick",heal(450),single=True),
    sch.spell("Adloquium",heal(300),
        shield_after("galvanize",1.8,group="gcd_healing_barrier"),
        shield_after("catalyze",1.8,critical_only=True),single=True),
    sch.spell("Succor",heal(200,PARTY),
          shield_after("galvanize",1.6,PARTY,group="gcd_healing_barrier")),
    sch.spell("Concitation",heal(200,PARTY),
        shield_after("galvanize",1.8,PARTY,group="gcd_healing_barrier")),
    sch.spell("Manifestation",heal(360),
          shield_after("galvanize",1.8,group="gcd_healing_barrier"),
          shield_after("catalyze",1.8,critical_only=True),single=True),
    sch.spell("Accession",heal(240,PARTY),
          shield_after("galvanize",1.8,PARTY,group="gcd_healing_barrier")),
    sch.ability("Energy Drain",heal(33,SELF),tags=("attack",)),  # Approximate lifesteal as potency.
    sch.ability("Lustrate",heal(600),cost="ether"),
    sch.ability("Indomitability",heal(400,PARTY),cost="ether"),
    sch.ability("Excogitation",delayed("excogitation",800,45,threshold=.5),cost="ether"),
    sch.ability("Sacred Soil",ground_hot("sacred_soil",100,15,mitigation(.9)),cost="ether"),
    sch.ability("Recitation",buff("recitation",15,
        CastModifier(RECITATION_ACTIONS,force_crit=True,free_cost=True),stacks=1)),
    sch.ability("Emergency Tactics",buff("emergency_tactics",15,
        CastModifier(ET_ACTIONS,convert_barrier=True),stacks=1)),
    sch.ability("Deployment Tactics",spread_galvanize),
    sch.ability("Dissipation",cancel_union,buff("dissipation",30,
        outgoing(1.2,action=action_filter(kind=SPELL)))),
    sch.ability("Protraction",buff("protraction",10,incoming(1.1),
        target=SELECTED,max_hp_ratio=.1)),
    sch.ability("Expedient",mit("expedient",20,.9,PARTY)),
    sch.ability("Seraphism",apply(status("seraphism_active",20),SELF),
        hot("seraphism",100,20,PARTY)),
    fairy("Whispering Dawn",hot("whispering_dawn",80,21,PARTY)),
    fairy("Angel's Whisper",hot("whispering_dawn",80,21,PARTY)),
    fairy("Fey Illumination",buff("fey_illumination",20,
        outgoing(1.1,action=action_filter(kind=SPELL)),mitigation(.95,"magic"),target=PARTY)),
    fairy("Seraphic Illumination",buff("fey_illumination",20,
        outgoing(1.1,action=action_filter(kind=SPELL)),mitigation(.95,"magic"),target=PARTY)),
    fairy("Fey Blessing",heal(320,PARTY)),
    fairy("Consolation",heal(250,PARTY),shield_after("seraphic_veil",1,PARTY)),
    sch.skill("Embrace",SPELL,heal(180,magic=False),pet=True),
    sch.skill("Seraphic Veil",SPELL,heal(180,magic=False),
          shield_after("seraphic_veil",1),pet=True),
    sch.ability("Aetherpact",fey_union,pet=True,aliases=("Fey Union",)),
)

# Astrologian
def essential_dignity_amount(ctx, actor):
    """Scale 400 to 900 potency as HP falls to 30%."""
    missing = 1-actor.hp/actor.max_hp
    return 400+500*min(1,max(0,missing/(1-.3))), 0

def synastry_amount(ctx, actor):
    """Copy 40% of the triggering raw heal as fixed HP."""
    return 0, (ctx.event.amount or 0)*.4

def store_macro_damage(ctx):
    """Accumulate incoming damage for Macrocosmos's later recovery."""
    ctx.status.stored += ctx.event.amount or 0

def macro_recovery(ctx):
    """Combine the potency heal with half the stored incoming damage."""
    raw = ctx.value(200,ctx.holder)[0]+ctx.status.stored*.5
    ctx.fixed(min(ctx.holder.max_hp,raw))

def neutral_shield(ctx, ratio, target):
    """Add the Aspected spell's shield only under Neutral Sect."""
    if ctx.find("neutral_sect",ctx.source):
        ctx.execute(shield_after("neutral_sect_shield",ratio,target))

neutral_single = partial(neutral_shield,ratio=2.5,target=SELECTED)
neutral_group = partial(neutral_shield,ratio=1.25,target=PARTY)

GIANT_STAR = status("giant_dominance",10,rules=(
    on((expire(),release()),heal(720,PARTY)),))
EARTHLY_STAR = status("earthly_dominance",10,rules=(
    on(expire(),apply(GIANT_STAR,SELF)),
    on(release(),heal(540,PARTY)),))

HOROSCOPE_HELIOS = status("horoscope_helios",30,rules=(
    on((expire(),release()),heal(400,HOLDER)),))
HOROSCOPE = status("horoscope",10,rules=(
    on(healed(filter=action_filter(ids=("ast.helios","ast.helios_conjunction",
                                        "ast.aspected_helios")),actor=SELF,target=HOLDER),
       apply(HOROSCOPE_HELIOS,HOLDER),remove(),once=True),
    on((expire(),release()),heal(200,HOLDER)),))

def collective(ctx):
    # Timeline specifies realized channel duration when the action is held.
    """Apply the initial buffs and optionally channel for the supplied duration."""
    duration = max(0,min(18,float(ctx.params.get("duration") or 0)))
    pulses = (mit("collective_unconscious",10,.9,PARTY),hot("wheel_of_fortune",100,15,PARTY))
    ctx.execute(*pulses)
    if duration:
        ctx.apply(status("collective_channel",duration,display=False,rules=(
            on(channel_tick(),*pulses),
            on(Trigger(EventKind.ACTION_RESOLVED,lambda s,e: e.actor is s.source
                       and e.skill.id!="ast.collective_unconscious"),remove(),once=True),
        )),ctx.source)

def horoscope(ctx):
    """Place Horoscope or settle its existing normal/enhanced statuses."""
    if any(ctx.statuses(id,PARTY) for id in ("horoscope","horoscope_helios")):
        ctx.execute(settle("horoscope",PARTY),settle("horoscope_helios",PARTY))
    else:
        ctx.execute(apply(HOROSCOPE,PARTY))

AST = (
    ast.spell("Benefic",heal(500),single=True),
    ast.spell("Benefic II",heal(800),single=True),
    ast.spell("Helios",heal(400,PARTY)),
    ast.spell("Aspected Benefic",heal(250),hot("aspected_benefic",250,15),
          neutral_single,single=True),
    ast.spell("Aspected Helios",heal(250,PARTY),hot("aspected_helios",150,15,PARTY),
          neutral_group),
    ast.spell("Helios Conjunction",heal(250,PARTY),
          hot("aspected_helios",175,15,PARTY),neutral_group),
    ast.ability("Essential Dignity",heal(essential_dignity_amount)),
    ast.ability("Synastry",bind_link("synastry"),
        apply(status("synastry",20,rules=(
            on(healed(filter=action_filter(tags=("single_heal_spell",)),actor=SELF),
                heal(synastry_amount,Linked("synastry"),magic=False)),)),SELF)),
    ast.ability("Collective Unconscious",collective),
    ast.ability("Celestial Opposition",heal(200,PARTY),
            hot("celestial_opposition",100,15,PARTY)),
    ast.ability("Earthly Star",apply(EARTHLY_STAR,SELF)),
    ast.ability("Stellar Detonation",
        settle("earthly_dominance"),settle("giant_dominance")),
    ast.ability("Celestial Intersection",heal(200),
        shield_after("celestial_intersection",2)),
    ast.ability("Horoscope",horoscope),
    ast.ability("Close Horoscope",settle("horoscope",PARTY),
        settle("horoscope_helios",PARTY),aliases=("closeHoroscope",)),
    ast.ability("Neutral Sect",buff("neutral_sect",20,
        outgoing(1.2,action=action_filter(kind=SPELL))),apply(status("suntouched",30),SELF)),
    ast.ability("Exaltation",mit("exaltation",8,.9,SELECTED),
            delayed("exaltation_heal",500,8)),
    ast.skill("Macrocosmos",SPELL,apply(status("macrocosmos",15,
            rules=(on(received(),store_macro_damage),
                   on((expire(),release()),macro_recovery))),PARTY),
          tags=("attack",)),
    ast.ability("Microcosmos",settle("macrocosmos",PARTY)),
    ast.ability("The Arrow",buff("the_arrow",15,incoming(1.1),target=SELECTED)),
    ast.ability("The Ewer",hot("the_ewer",200,15)),
    ast.ability("The Spire",barrier("the_spire",400,30)),
    ast.ability("The Bole",mit("the_bole",15,.9,SELECTED)),
    ast.ability("Lady of Crowns",heal(400,PARTY)),
    ast.ability("Sun Sign",mit("sun_sign",15,.9,PARTY),
        remove("suntouched",SELF)),
)

# Sage
def haima_barriers(id, potency, final_potency, duration, target=SELECTED):
    """Share Haima/Panhaima's counter and independent shield lifetimes."""
    counter = status(f"{id}_stacks", duration, stacks=5, snapshot=Snapshot.BOTH,
                     source_independent=True,
                     rules=(on(expire(), heal(per_stack(final_potency), HOLDER)),))
    def refill(ctx):
        if (stacks := ctx.find(counter.id)) and stacks.stacks:
            stacks.stacks -= 1
            ctx.apply(shield, barrier_override=ctx.status.original_barrier)
    shield = status(id, duration, barrier=potency, rules=(on(broken(), refill),))
    def effect(ctx):
        for actor in ctx.targets(target):
            # Only an accepted shield replaces its associated stack window.
            if ctx.apply(shield, actor):
                ctx.apply(counter, actor)
    return effect

def pepsis(ctx):
    """Consume the caster's eligible Eukrasian shields for recovery."""
    for actor in ctx.targets(PARTY):
        for id,potency in (("eukrasian_diagnosis",450),("eukrasian_prognosis",350)):
            if (inst := ctx.find(id,actor)) and inst.barrier:
                ctx.discard(inst)
                ctx.heal(potency,actor)
                break

KARDIA = status("kardia",None,rules=(
    on(action(filter=action_filter(kind=SPELL),landed=True),
       heal(170,Linked("kardia"),magic=False,tag="kardia_heal")),))

SAGE_ATTACKS = ("Dosis", "Dosis II", "Dosis III", "Dyskrasia", "Dyskrasia II",
    "Eukrasian Dosis", "Eukrasian Dosis II", "Eukrasian Dosis III", "Eukrasian Dyskrasia",
    "Phlegma", "Phlegma II", "Phlegma III", "Toxikon", "Toxikon II")

SGE = (
    sge.spell("Diagnosis",heal(450),single=True,aliases=("Dignosis",)),
    sge.spell("Prognosis",heal(300,PARTY)),
    sge.spell("Eukrasian Diagnosis",heal(300),
        shield_after("eukrasian_diagnosis",1.8,group="gcd_healing_barrier"),
        shield_after("differential_diagnosis",1.8,critical_only=True),single=True,
        aliases=("EkurasianDignosis",)),
    sge.spell("Eukrasian Prognosis",heal(100,PARTY),
        shield_after("eukrasian_prognosis",3.2,PARTY,group="gcd_healing_barrier"),
        aliases=("EkurasianPrognosis",)),
    sge.spell("Eukrasian Prognosis II",heal(100,PARTY),
        shield_after("eukrasian_prognosis",3.6,PARTY,group="gcd_healing_barrier")),
    sge.spell("Pneuma",heal(600,PARTY),tags=("attack",)),
    sge.ability("Kardia",bind_link("kardia"),apply(KARDIA,SELF)),
    sge.ability("Soteria",buff("soteria",15,
        outgoing(1.7,action=action_filter(tags=("kardia_heal",)),consume=1),stacks=4)),
    sge.ability("Zoe",buff("zoe",30,
        outgoing(1.5,action=action_filter(tags=("healing_spell",)),consume=1),stacks=1)),
    sge.ability("Physis",hot("physis",100,15,PARTY)),
    sge.ability("Physis II",buff("physis_ii_heal",15,incoming(1.1),target=PARTY),
        hot("physis",130,15,PARTY)),
    sge.ability("Druochole",heal(600)),
    sge.ability("Kerachole",mit("kerachole_mit",15,.9,PARTY,
        exclusive_group="kerachole_taurochole"),hot("kerachole",100,15,PARTY)),
    sge.ability("Ixochole",heal(400,PARTY)),
    sge.ability("Taurochole",heal(700),mit("taurochole",15,.9,SELECTED,
        exclusive_group="kerachole_taurochole")),
    sge.ability("Pepsis",pepsis),
    sge.ability("Haima",haima_barriers("haima",300,150,15)),
    sge.ability("Panhaima",haima_barriers("panhaima",200,100,15,PARTY)),
    sge.ability("Holos",heal(300,PARTY),shield_after("holos_barrier",1,PARTY),
        mit("holos",20,.9,PARTY)),
    sge.ability("Krasis",buff("krasis",10,incoming(1.2),target=SELECTED)),
    sge.ability("Philosophia",apply(status("philosophia",20,
        modifiers=(outgoing(1.2,action=action_filter(kind=SPELL)),),
        rules=(on(action(filter=action_filter(kind=SPELL)),heal(150,PARTY,magic=False)),)),SELF)),
    sge.skill("Attack GCD",SPELL,tags=("attack",),aliases=("GCD",*SAGE_ATTACKS)),
)

SKILLS = WHM + SCH + AST + SGE + tuple(
    book.skill("Esuna",SPELL,lambda ctx: ctx.battle.cleanse(ctx.selected))
    for book in (whm,sch,ast,sge)) + tuple(
    book.ability(name,heal(max_hp_fraction(ratio),PARTY))
    for book in (whm,sch,ast,sge)
    for name,ratio in (("Healing Wind",.25),("Breath of the Earth",.6)))
