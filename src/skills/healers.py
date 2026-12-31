"""Healing effects for WHM, SCH, AST and SGE (level 100 PvE).

Explicitly named lower-level actions retain their respective tooltip values.
Spatial effects assume all party members are in range.
"""
from .dsl import *

def spell(job, key, name, *effects, single=False, cost="gcd", tags=(), aliases=()):
    return skill(job, key, name, SPELL, *effects, cost=cost, aliases=aliases,
                 tags=("healing_spell", *(("single_heal_spell",) if single else ()), *tags))

def ability(job, key, name, *effects, **kwargs):
    return skill(job, key, name, ABILITY, *effects, **kwargs)

def shield_after(id, ratio, target=SELECTED, *, group=None, critical_only=False):
    return barrier(id, PreviousHealFraction(ratio, critical_only), 30, target,
                   barrier_group=group)

# White mage
@define_skill("whm", "liturgy_of_the_bell", "Liturgy of the Bell", ABILITY)
def bell():
    return apply(status("bell", 20, stacks=5, rules=(
        on(received(), heal(400, PARTY), cooldown=1, consume=1),
        on((expire(), release()), heal(PerStack(200), PARTY)),
    )), SELF)

def bell_cast(ctx):
    if ctx.find("bell", ctx.source):
        ctx.execute(settle("bell"))
    else:
        ctx.execute(*bell.effects)

CONFESSION = status("confession", 10, modifiers=(mitigation(.9),),
    rules=(on(healed(filter=action_filter(ids=(
        "whm.medica", "whm.medica_ii", "whm.medica_iii", "whm.cure_iii",
        "whm.afflatus_rapture")), actor=SELF, target=HOLDER),
        heal(200, HOLDER, magic=False)),))

WHM = (
    spell("whm", "cure", "Cure", heal(500), single=True),
    spell("whm", "cure_ii", "Cure II", heal(800), single=True),
    spell("whm", "regen", "Regen", hot("regen", 250, 18), single=True),
    spell("whm", "medica", "Medica", heal(400, PARTY)),
    spell("whm", "cure_iii", "Cure III", heal(600, PARTY)),
    spell("whm", "medica_ii", "Medica II", heal(250, PARTY), hot("medica_ii",150,15,PARTY)),
    spell("whm", "medica_iii", "Medica III", heal(250, PARTY), hot("medica_iii",175,15,PARTY)),
    spell("whm", "afflatus_solace", "Afflatus Solace", heal(800), single=True, cost=None),
    spell("whm", "afflatus_rapture", "Afflatus Rapture", heal(400,PARTY), cost=None),
    ability("whm", "benediction", "Benediction", heal(full_hp())),
    ability("whm", "tetragrammaton", "Tetragrammaton", heal(700)),
    ability("whm", "assize", "Assize", heal(400,PARTY), tags=("attack",)),
    ability("whm", "asylum", "Asylum", hot("asylum",100,24,PARTY,
            snapshot=Snapshot.SOURCE, modifiers=(incoming(1.1),))),
    ability("whm", "plenary_indulgence", "Plenary Indulgence", apply(CONFESSION,PARTY)),
    ability("whm", "temperance", "Temperance",
            buff("temperance",20,outgoing(1.2,action=action_filter(kind=SPELL))),
            mit("temperance_mit",20,.9,PARTY)),
    ability("whm", "liturgy_of_the_bell", "Liturgy of the Bell", Custom(bell_cast)),
    ability("whm", "close_bell", "Close Bell", settle("bell"), aliases=("closeTheBell", "BellEnd")),
    ability("whm", "divine_benison", "Divine Benison", barrier("divine_benison",500,15)),
    ability("whm", "aquaveil", "Aquaveil", mit("aquaveil",8,.85,SELECTED)),
    ability("whm", "divine_caress", "Divine Caress",
        barrier("divine_caress",400,10,PARTY, rules=(
            on((expire(),broken()),hot("divine_aura",200,15,HOLDER),once=True),),
            expire_on_break=True)),
)

# Scholar. A shield is computed from the uncapped healing amount, not effective HP.
RECITATION_ACTIONS = action_filter(ids=("sch.adloquium","sch.succor","sch.concitation",
    "sch.indomitability","sch.excogitation"))
ET_ACTIONS = action_filter(ids=("sch.adloquium","sch.succor","sch.concitation",
                                "sch.manifestation","sch.accession"))

def spread_galvanize(ctx):
    found = ctx.find("galvanize", ctx.selected)
    if not found or not found.barrier:
        return
    # Copy the existing remaining numeric barrier, keeping the original target intact.
    for actor in ctx.targets(PARTY):
        if actor is not ctx.selected:
            remaining = (found.expires_at - ctx.battle.now) / 1000
            # Direct clone avoids recalculating the source/recipient's healing buffs.
            ctx.battle.copy_barrier(ctx, found, actor, remaining)

def fey_union(ctx):
    # The supplied channel length is intentional; the fairy gauge/AI is outside this pass.
    existing = next((s for a in ctx.battle.actors.values() for s in a.statuses.values()
                     if s.source is ctx.source and s.spec.id == "fey_union"), None)
    if existing:
        ctx.discard(existing)
        return
    duration = float(ctx.params.get("duration") or 0)
    if duration <= 0:
        ctx.diagnostic("Fey Union requires a positive duration (channel input)")
        return
    ctx.execute(channel_hot("fey_union", 300, duration, SELECTED))

def cancel_union(ctx):
    for actor in ctx.battle.actors.values():
        if inst := ctx.find("fey_union", actor):
            ctx.discard(inst)

def energy_drain(ctx):
    damage = ctx.params.get("damage")
    fraction = ctx.battle.lifesteal_fractions.get(ctx.skill.id)
    if damage is None or fraction is None:
        ctx.diagnostic("requires outgoing damage and a configured lifesteal fraction")
    else:
        ctx.battle.heal_fixed(ctx,ctx.source,int(damage*fraction))

def fairy(name, key, *effects, **kwargs):
    return ability("sch",key,name,Custom(cancel_union),*effects,pet=True,**kwargs)

SCH = (
    spell("sch","physick","Physick",heal(450),single=True),
    spell("sch","adloquium","Adloquium",heal(300),
          shield_after("galvanize",1.8,group="gcd_healing_barrier"),
          shield_after("catalyze",1.8,critical_only=True),single=True),
    spell("sch","succor","Succor",heal(200,PARTY),
          shield_after("galvanize",1.6,PARTY,group="gcd_healing_barrier")),
    spell("sch","concitation","Concitation",heal(200,PARTY),
          shield_after("galvanize",1.8,PARTY,group="gcd_healing_barrier")),
    spell("sch","manifestation","Manifestation",heal(360),
          shield_after("galvanize",1.8,group="gcd_healing_barrier"),
          shield_after("catalyze",1.8,critical_only=True),single=True),
    spell("sch","accession","Accession",heal(240,PARTY),
          shield_after("galvanize",1.8,PARTY,group="gcd_healing_barrier")),
    ability("sch","lustrate","Lustrate",heal(600),cost="ether"),
    ability("sch","indomitability","Indomitability",heal(400,PARTY),cost="ether"),
    ability("sch","excogitation","Excogitation",delayed("excogitation",800,45,threshold=.5),cost="ether"),
    ability("sch","sacred_soil","Sacred Soil",hot("sacred_soil",100,15,PARTY,
        snapshot=Snapshot.SOURCE,modifiers=(mitigation(.9),)),cost="ether"),
    ability("sch","recitation","Recitation",buff("recitation",15,
        outgoing(action=RECITATION_ACTIONS,force_crit=True,free_cost=True,consume=1),stacks=1)),
    ability("sch","emergency_tactics","Emergency Tactics",buff("emergency_tactics",15,
        outgoing(action=ET_ACTIONS,convert_barrier=True,consume=1),stacks=1)),
    ability("sch","deployment_tactics","Deployment Tactics",Custom(spread_galvanize)),
    ability("sch","dissipation","Dissipation",Custom(cancel_union),buff("dissipation",30,
        outgoing(1.2,action=action_filter(kind=SPELL)))),
    ability("sch","protraction","Protraction",buff("protraction",10,incoming(1.1),
        target=SELECTED,max_hp_ratio=.1)),
    ability("sch","expedient","Expedient",mit("expedient",20,.9,PARTY)),
    ability("sch","seraphism","Seraphism",hot("seraphism",100,20,PARTY)),
    fairy("Whispering Dawn","whispering_dawn",hot("whispering_dawn",80,21,PARTY)),
    fairy("Angel's Whisper","angels_whisper",hot("whispering_dawn",80,21,PARTY)),
    fairy("Fey Illumination","fey_illumination",buff("fey_illumination",20,
        outgoing(1.1,action=action_filter(kind=SPELL)),mitigation(.95,"magic"),target=PARTY)),
    fairy("Seraphic Illumination","seraphic_illumination",buff("fey_illumination",20,
        outgoing(1.1,action=action_filter(kind=SPELL)),mitigation(.95,"magic"),target=PARTY)),
    fairy("Fey Blessing","fey_blessing",heal(320,PARTY)),
    fairy("Consolation","consolation",heal(250,PARTY),shield_after("consolation",1,PARTY)),
    skill("sch","embrace","Embrace",SPELL,heal(180,magic=False),pet=True),
    skill("sch","seraphic_veil","Seraphic Veil",SPELL,heal(180,magic=False),
          shield_after("seraphic_veil",1),pet=True),
    ability("sch","aetherpact","Aetherpact",Custom(fey_union),pet=True,aliases=("Fey Union",)),
    ability("sch","energy_drain","Energy Drain",Custom(energy_drain),tags=("attack",),cost="ether"),
)

# Astrologian
def neutral_shield(ctx, ratio, target):
    if ctx.find("neutral_sect",ctx.source):
        ctx.execute(shield_after("neutral_sect_shield",ratio,target))

def neutral_single(ctx):
    neutral_shield(ctx,2.5,SELECTED)

def neutral_group(ctx):
    neutral_shield(ctx,1.25,PARTY)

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

def horoscope(ctx):
    active = any(ctx.find(id,actor) for id in ("horoscope","horoscope_helios")
                 for actor in ctx.targets(PARTY))
    if active:
        ctx.execute(settle("horoscope",PARTY),settle("horoscope_helios",PARTY))
    else:
        ctx.execute(apply(HOROSCOPE,PARTY))

def stellar_detonation(ctx):
    ctx.execute(settle("earthly_dominance"),settle("giant_dominance"))

AST = (
    spell("ast","benefic","Benefic",heal(500),single=True),
    spell("ast","benefic_ii","Benefic II",heal(800),single=True),
    spell("ast","helios","Helios",heal(400,PARTY)),
    spell("ast","aspected_benefic","Aspected Benefic",heal(250),hot("aspected_benefic",250,15),
          Custom(neutral_single),single=True),
    spell("ast","aspected_helios","Aspected Helios",heal(250,PARTY),hot("aspected_helios",150,15,PARTY),
          Custom(neutral_group)),
    spell("ast","helios_conjunction","Helios Conjunction",heal(250,PARTY),
          hot("aspected_helios",175,15,PARTY),Custom(neutral_group)),
    ability("ast","essential_dignity","Essential Dignity",heal(HPScaled(400,900,.3))),
    ability("ast","synastry","Synastry",BindLink("synastry"),
        apply(status("synastry",20,rules=(
            on(healed(filter=action_filter(tags=("single_heal_spell",)),actor=SELF),
                heal(EventFraction(Field.HEAL,.4),Linked("synastry"),magic=False)),)),SELF)),
    ability("ast","collective_unconscious","Collective Unconscious",
        mit("collective_unconscious",10,.9,PARTY),hot("wheel_of_fortune",100,15,PARTY)),
    ability("ast","celestial_opposition","Celestial Opposition",heal(200,PARTY),
            hot("celestial_opposition",100,15,PARTY)),
    ability("ast","earthly_star","Earthly Star",apply(EARTHLY_STAR,SELF)),
    ability("ast","stellar_detonation","Stellar Detonation",Custom(stellar_detonation)),
    ability("ast","celestial_intersection","Celestial Intersection",heal(200),
        shield_after("celestial_intersection",2)),
    ability("ast","horoscope","Horoscope",Custom(horoscope)),
    ability("ast","close_horoscope","Close Horoscope",settle("horoscope",PARTY),
        settle("horoscope_helios",PARTY),aliases=("closeHoroscope",)),
    ability("ast","neutral_sect","Neutral Sect",buff("neutral_sect",20,
        outgoing(1.2,action=action_filter(kind=SPELL)))),
    ability("ast","exaltation","Exaltation",mit("exaltation",8,.9,SELECTED),
            delayed("exaltation_heal",500,8)),
    skill("ast","macrocosmos","Macrocosmos",SPELL,apply(status("macrocosmos",15,
            rules=(on(received(),StoreEvent(Field.DAMAGE)),
                   on((expire(),release()),heal(StoredDamage(200,.5),HOLDER)))),PARTY),
          tags=("attack",)),
    ability("ast","microcosmos","Microcosmos",settle("macrocosmos",PARTY)),
    ability("ast","the_arrow","The Arrow",buff("the_arrow",15,incoming(1.1),target=SELECTED)),
    ability("ast","the_ewer","The Ewer",hot("the_ewer",200,15)),
    ability("ast","the_spire","The Spire",barrier("the_spire",400,30)),
    ability("ast","the_bole","The Bole",mit("the_bole",15,.9,SELECTED)),
    ability("ast","lady_of_crowns","Lady of Crowns",heal(400,PARTY)),
    ability("ast","sun_sign","Sun Sign",mit("sun_sign",15,.9,PARTY)),
)

# Sage
def pepsis(ctx):
    for actor in ctx.targets(PARTY):
        for id,potency in (("eukrasian_diagnosis",450),("eukrasian_prognosis",350)):
            if inst := ctx.find(id,actor):
                if inst.barrier:
                    ctx.discard(inst)
                    ctx.heal(potency,actor)
                    break

KARDIA = status("kardia",None,rules=(
    on(action(filter=action_filter(tags=("kardia_attack",))),
       heal(170,Linked("kardia"),magic=False,tag="kardia_heal")),))

KARDIA_ATTACKS = (
    ("dosis","Dosis"),("dosis_ii","Dosis II"),("dosis_iii","Dosis III"),
    ("phlegma","Phlegma"),("phlegma_ii","Phlegma II"),("phlegma_iii","Phlegma III"),
    ("dyskrasia","Dyskrasia"),("dyskrasia_ii","Dyskrasia II"),
    ("eukrasian_dosis","Eukrasian Dosis"),("eukrasian_dosis_ii","Eukrasian Dosis II"),
    ("eukrasian_dosis_iii","Eukrasian Dosis III"),("eukrasian_dyskrasia","Eukrasian Dyskrasia"),
    ("toxikon","Toxikon"),("toxikon_ii","Toxikon II"),
)

SGE = (
    spell("sge","diagnosis","Diagnosis",heal(450),single=True,aliases=("Dignosis",)),
    spell("sge","prognosis","Prognosis",heal(300,PARTY)),
    spell("sge","eukrasian_diagnosis","Eukrasian Diagnosis",heal(300),
        shield_after("eukrasian_diagnosis",1.8,group="gcd_healing_barrier"),
        shield_after("differential_diagnosis",1.8,critical_only=True),single=True,
        aliases=("EkurasianDignosis",)),
    spell("sge","eukrasian_prognosis","Eukrasian Prognosis",heal(100,PARTY),
        shield_after("eukrasian_prognosis",3.2,PARTY,group="gcd_healing_barrier"),
        aliases=("EkurasianPrognosis",)),
    spell("sge","eukrasian_prognosis_ii","Eukrasian Prognosis II",heal(100,PARTY),
        shield_after("eukrasian_prognosis",3.6,PARTY,group="gcd_healing_barrier")),
    spell("sge","pneuma","Pneuma",heal(600,PARTY),tags=("attack","kardia_attack")),
    ability("sge","kardia","Kardia",BindLink("kardia"),apply(KARDIA,SELF)),
    ability("sge","soteria","Soteria",buff("soteria",15,
        outgoing(1.7,action=action_filter(tags=("kardia_heal",)),consume=1),stacks=4)),
    ability("sge","zoe","Zoe",buff("zoe",30,
        outgoing(1.5,action=action_filter(tags=("healing_spell",)),consume=1),stacks=1)),
    ability("sge","physis","Physis",hot("physis",100,15,PARTY)),
    ability("sge","physis_ii","Physis II",hot("physis",130,15,PARTY,
        modifiers=(incoming(1.1),))),
    ability("sge","druochole","Druochole",heal(600)),
    ability("sge","kerachole","Kerachole",mit("kerachole_mit",15,.9,PARTY,
        exclusive_group="kerachole_taurochole"),hot("kerachole",100,15,PARTY)),
    ability("sge","ixochole","Ixochole",heal(400,PARTY)),
    ability("sge","taurochole","Taurochole",heal(700),mit("taurochole",15,.9,SELECTED,
        exclusive_group="kerachole_taurochole")),
    ability("sge","pepsis","Pepsis",Custom(pepsis)),
    ability("sge","haima","Haima",stacked_barrier("haima",300,150,15)),
    ability("sge","panhaima","Panhaima",stacked_barrier("panhaima",200,100,15,PARTY)),
    ability("sge","holos","Holos",heal(300,PARTY),shield_after("holos_barrier",1,PARTY),
        mit("holos",20,.9,PARTY)),
    ability("sge","krasis","Krasis",buff("krasis",10,incoming(1.2),target=SELECTED)),
    ability("sge","philosophia","Philosophia",apply(status("philosophia",20,
        modifiers=(outgoing(1.2,action=action_filter(kind=SPELL)),),
        rules=(on(action(filter=action_filter(kind=SPELL)),heal(150,PARTY,magic=False)),)),SELF)),
) + tuple(skill("sge",key,name,SPELL,tags=("attack","kardia_attack"),event_only=True)
          for key,name in KARDIA_ATTACKS)

SKILLS = WHM + SCH + AST + SGE
