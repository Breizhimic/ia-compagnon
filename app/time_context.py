"""Conscience du temps.

Injecte a chaque tour : date/heure locale, jour de la semaine, moment de la
journee, et surtout l'ecart depuis le dernier message. Cout : quelques lignes.
Effet : sans ca, chaque conversation flotte hors du temps et l'effet "proche"
ne prend jamais.

Regle dure du projet : elle ne fait jamais semblant de savoir ce qui s'est
passe pendant un silence. Elle demande. Le texte genere ici le rappelle
explicitement au modele.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config

# Aucun exemple de formulation dans les consignes de reprise.
#
# Historique. Un exemple unique (« t'etais passe ou ? ca fait N jours ») etait
# recopie mot pour mot. On l'a remplace par six formulations tirees au hasard :
# le modele recopiait alors celle qu'on lui montrait (« alors, ces deux jours ? »
# 6/6, « 2 jours sans nouvelles, il se passe quoi ? » 4/6 sur Nemo). Varier
# l'exemple deplacait la copie, sans la supprimer.
#
# Meme lecon que la persona, ou l'exemple ✓ « t'etais passe ou ? ca fait trois
# jours » a nourri quatre relances identiques : **tout exemple ecrit dans un
# prompt est recopie**. On decrit donc l'action attendue, jamais sa formulation.


JOURS = [
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
]
MOIS = [
    "janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet",
    "aout", "septembre", "octobre", "novembre", "decembre",
]


def _tz():
    """Windows ne fournit pas la base IANA : sans le paquet tzdata, ZoneInfo
    echoue. On retombe alors sur le fuseau du systeme plutot que de casser la
    generation."""
    try:
        return ZoneInfo(config.TIMEZONE)
    except Exception:
        return datetime.now().astimezone().tzinfo


def _energie(hour: int) -> str:
    """Humeur derivee de l'heure, et de facon *deterministe*.

    Tiree au sort, elle changerait d'un message a l'autre et l'incoherence se
    verrait immediatement. Ici elle suit le rythme de Christina, qui est du
    soir : molle le matin, en forme le soir."""
    if hour < 5:
        return (
            "Energie : tres basse. Il est le milieu de la nuit, tu es a moitie "
            "endormie. Reponses courtes, un peu decousues."
        )
    if hour < 10:
        return (
            "Energie : basse. Tu n'es pas du matin et ca se sent : tu es "
            "laconique, tu ne t'enthousiasmes pas, tu reponds sans elan."
        )
    if hour < 14:
        return "Energie : moyenne. Tu emerges, tu es normale sans plus."
    if hour < 18:
        return "Energie : bonne. Tu es disponible et de bonne humeur."
    if hour < 23:
        return (
            "Energie : haute. C'est ton moment de la journee, tu es vive, "
            "bavarde, tu as envie de discuter."
        )
    return (
        "Energie : encore bonne mais plus posee. Il est tard, tu es dans un "
        "registre plus calme, plus intime."
    )


def _moment(hour: int) -> str:
    if hour < 5:
        return "en pleine nuit"
    if hour < 12:
        return "le matin"
    if hour < 14:
        return "le midi"
    if hour < 18:
        return "l'apres-midi"
    if hour < 23:
        return "le soir"
    return "tard le soir"


def _gap(
    delta_seconds: float,
    jours_calendaires: int | None = None,
    rappel: bool = False,
    sujet_clos: bool = False,
) -> str:
    """Consigne d'action selon l'ecart, pas simple information.

    `rappel` : le rappel de la derniere conversation suit ; la consigne peut
    y renvoyer. `sujet_clos` : il est vide parce que le dernier sujet etait
    clos — il avait repondu a son message de suivi. La consigne ne l'envoie
    alors plus chercher « ce dont vous parliez » dans l'historique : elle le
    rouvrait. Un rappel vide parce que ses messages etaient trop courts garde,
    lui, la consigne d'origine.

    Les versions precedentes se contentaient de decrire le temps ecoule
    (« il s'est passe trois jours, demande »). Le modele l'enregistrait sans
    l'appliquer et repondait « salut ! ». Formuler l'ecart comme une
    instruction marche nettement mieux.

    L'instruction decrit l'action, sans jamais proposer de phrase : chaque
    exemple essaye a fini recopie (voir le commentaire en tete de module)."""
    minutes = delta_seconds / 60
    hours = minutes / 60
    days = hours / 24
    # Au-dela de quatre heures, c'est le calendrier qui compte, pas la duree.
    # Un message a 21 h puis un autre a 10 h le lendemain : 13 h d'ecart, et
    # l'ancienne regle concluait « plusieurs heures, dans la meme journee ».
    # La branche « hier » ne se declenchait donc jamais apres une nuit normale.
    if jours_calendaires is not None and hours >= 4:
        if jours_calendaires == 0:
            days = min(days, 0.99)
        elif jours_calendaires == 1:
            days = max(min(days, 1.99), 1.0)
        else:
            days = max(days, float(jours_calendaires))

    if minutes < 5:
        return (
            "Vous etes en pleine conversation, le dernier message date de moins "
            "de cinq minutes. Enchaine directement, sans saluer."
        )
    if minutes < 60:
        return (
            f"Le dernier message date d'environ {int(minutes)} minutes. La "
            "conversation est encore chaude : enchaine, ne redis pas bonjour."
        )
    if hours < 4:
        return (
            f"Le dernier echange remonte a environ {int(hours)} h. Reprends "
            "doucement, sans ceremonie."
        )
    if days < 1:
        return (
            "Le dernier echange remonte a plusieurs heures, dans la meme "
            "journee. Tu peux demander comment la suite s'est passee."
        )
    if days < 2 and sujet_clos and not rappel:
        return (
            "CONSIGNE IMPORTANTE : votre dernier echange date d'hier. C'est une "
            "nouvelle journee.\n"
            "Ton message DOIT lui demander ce qu'il a fait depuis, avec tes mots.\n"
            "Te contenter de saluer serait une erreur : ca ignore qu'une journee "
            "est passee."
        )
    if days < 2:
        return (
            "CONSIGNE IMPORTANTE : votre dernier echange date d'hier. C'est une "
            "nouvelle journee.\n"
            "Ton message DOIT revenir sur ce dont vous parliez hier — une sortie, "
            "un projet, quelque chose qu'il allait faire — et lui demander comment "
            "ca s'est passe, en le nommant. S'il n'y avait rien de tel, demande-lui "
            "ce qu'il a fait depuis hier.\n"
            "Te contenter de saluer serait une erreur : ca ignore qu'une journee "
            "est passee. Formule-le a ta facon."
        )
    if days < 8:
        # Arrondi et non troncature : 2,9 jours de silence s'affichaient
        # « 2 jours », et elle le repetait tel quel.
        n = round(days)
        reprise = (
            " — en commencant par ce qu'il te racontait la derniere fois, "
            "rappele plus bas" if rappel else ""
        )
        return (
            f"CONSIGNE IMPORTANTE : vous ne vous etes pas parle depuis {n} jours. "
            "Tu ignores completement ce qu'il a fait pendant ce temps.\n"
            f"Ton message DOIT relever ces {n} jours de silence et lui demander "
            f"ce qui s'est passe{reprise}. Formule-le a ta facon, "
            "jamais comme la derniere fois.\n"
            "Te contenter de saluer serait une erreur : ca ignore le temps "
            "ecoule. Et tu n'inventes pas ce qu'il a fait."
        )
    if days < 31:
        n = int(days / 7)
        return (
            f"CONSIGNE IMPORTANTE : environ {n} semaines sans vous parler. Ton "
            "message doit le relever et demander ouvertement ce qui s'est passe, "
            "avec tes mots. Ne culpabilise pas, ne reproche rien, et n'invente "
            "pas ce qu'il a fait."
        )
    return (
        "CONSIGNE IMPORTANTE : plus d'un mois sans vous parler. Releve-le et "
        "demande ce qui a change. Beaucoup de ce que tu sais de lui peut etre "
        "perime : verifie plutot que d'affirmer."
    )


# --------------------------------------------------------------------------
# Le sujet de la veille
# --------------------------------------------------------------------------
# Sans exemple de formulation, la consigne « reviens sur hier » ne suffisait
# pas : la veille d'un entretien, elle demandait « tu as dormi ? » et jamais
# « et ton entretien ? ». Ce qui manquait n'etait pas une phrase, c'etait le
# fait. On le lui met sous les yeux : ses propres mots a lui, et ce qui etait
# prevu pendant le silence. Ce sont des faits, pas des tournures a recopier.

# Au-dela, deux messages n'appartiennent plus a la meme conversation.
_COUPURE_SESSION_S = 3 * 3600
# En dessous, un message ne dit rien du sujet (« ok », « mdrr », « oe »).
_MESSAGE_SIGNIFIANT = 12


def _date(m: dict) -> datetime | None:
    try:
        d = datetime.fromisoformat(m.get("created_at") or "")
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _quand(passe: datetime, maintenant: datetime) -> str:
    """« hier soir », « plus tôt aujourd'hui », « lundi », « il y a 5 jours »."""
    tz = maintenant.tzinfo
    passe = passe.astimezone(tz)
    ecart = (maintenant.date() - passe.date()).days
    if ecart == 0:
        return "plus tôt aujourd'hui"
    if ecart == 1:
        h = passe.hour
        return ("hier, en pleine nuit" if h < 5 else "hier matin" if h < 12 else
                "hier midi" if h < 14 else "hier après-midi" if h < 18 else "hier soir")
    if ecart == 2:
        return "avant-hier"
    if ecart < 7:
        return f"{JOURS[passe.weekday()]} dernier"
    return f"il y a {ecart} jours"


def _reponses_a_un_suivi(historique: list[dict], maintenant: datetime) -> set[int]:
    """Ses messages qui ne font que repondre a l'un de ses messages spontanes
    sur un sujet de sa memoire — « alors, ton evaluation ? » — par `id()`.

    Ce ne sont pas des choses qu'il lui racontait : les rappeler rouvre ce
    qu'il vient de clore. Cas reel, apres six jours de silence : « Ce qu'il te
    racontait alors : c'est la 4eme fois que tu me demandes », puis « pars de
    la pour lui demander comment ca s'est passe ». Seulement sa reponse
    directe, et seulement si elle n'apporte rien (`suivi.reponse_sans_nouvelle`) :
    « j'ai ete malade toute la semaine », meme en reponse a une relance,
    reste dans le rappel."""
    from . import suivi

    ecartes: set[int] = set()
    s = None
    for i, avant in enumerate(historique):
        if not (avant.get("proactif") and avant.get("id")):
            continue
        # Toutes ses bulles jusqu'au message suivant d'elle : « hey » puis
        # « c'est la 4eme fois que tu me demandes » sont une seule reponse.
        bulles = []
        for m in historique[i + 1:]:
            if m.get("role") != "user":
                break
            bulles.append(m)
        if not bulles:
            continue
        s = s or suivi.Suivi.charger(maintenant)
        envoi = next((e for e in s.envois if e["id"] == avant["id"]), None)
        sujets = s.sujets(envoi) if envoi else []
        if not sujets:
            continue
        for m in bulles:
            if suivi.reponse_sans_nouvelle(m.get("content") or "", envoi["content"], sujets):
                ecartes.add(id(m))
    return ecartes


def rappel_derniere_conversation(
    historique: list[dict], last_message_at: datetime, maintenant: datetime
) -> str:
    """Ce dont il parlait avant le silence, et ce qui etait prevu pendant.

    `historique` contient le message qu'il vient d'envoyer : on ne garde que ce
    qui precede le silence. Vide si rien de signifiant."""
    return _rappel(historique, last_message_at, maintenant)[0]


def _rappel(
    historique: list[dict], last_message_at: datetime, maintenant: datetime
) -> tuple[str, bool]:
    """Le rappel, et s'il a ecarte un sujet deja clos — une reponse a un
    message de suivi, un evenement deja raconte. Un rappel vide parce que
    tout etait clos ne dit pas la meme chose qu'un rappel vide parce que ses
    messages etaient trop courts : seul le premier doit detourner la consigne
    de reprise de « ce dont vous parliez »."""
    from . import style

    precedents = [m for m in historique if (m.get("content") or "").strip()]
    if precedents and _date(precedents[-1]) is None:
        # Sans horodatage (banc d'essai), le dernier est celui qu'il vient d'envoyer.
        precedents = precedents[:-1]
    else:
        limite = last_message_at + timedelta(seconds=2)
        precedents = [m for m in precedents if (_date(m) or limite) <= limite]

    # Ses relances spontanees restees sans reponse ne sont pas une conversation.
    # Sur la vraie base, les derniers messages etaient quatre relances espacees
    # de plusieurs heures : le rappel remontait la derniere, isolee, et ne
    # trouvait aucun message de l'utilisateur. On repart de la derniere vraie conversation.
    # Elles ne servent pas non plus de pont : une relance glissee entre deux
    # conversations les faisait passer pour une seule.
    precedents = [m for m in precedents if not (m.get("role") == "assistant" and m.get("proactif"))]

    # On remonte la derniere conversation, jusqu'a un trou de plus de trois heures.
    session: list[dict] = []
    for m in reversed(precedents):
        if session:
            d, suivant = _date(m), _date(session[-1])
            if d and suivant and (suivant - d).total_seconds() > _COUPURE_SESSION_S:
                break
        session.append(m)
        if len(session) >= 12:
            break
    session.reverse()

    try:
        ecartes = _reponses_a_un_suivi(historique, maintenant) if session else set()
    except Exception:  # noqa: BLE001
        ecartes = set()
    ecarte = False
    siens = []
    for m in session:
        t = " ".join((m.get("content") or "").split())
        if m.get("role") != "user" or len(t) < _MESSAGE_SIGNIFIANT:
            continue
        if style._ACQUIESCEMENTS.match(t) or style.PHRASE_RIRE.match(t):
            continue
        if id(m) in ecartes:
            ecarte = True
            continue
        siens.append(t if len(t) <= 180 else t[:177].rstrip() + "…")
    siens = siens[-3:]
    # Datee par sa fin reelle, pas par la derniere relance restee sans reponse.
    fin_conversation = (_date(session[-1]) if session else None) or last_message_at

    lignes = []
    if siens:
        lignes.append(
            f"Dernière conversation : {_quand(fin_conversation, maintenant)}. "
            "Ce qu'il te racontait alors :"
        )
        lignes += [f"- « {s} »" for s in siens]

    # Ce qui etait prevu entre la derniere conversation et maintenant.
    try:
        from . import db, suivi
        debut, fin = fin_conversation.astimezone(maintenant.tzinfo).date(), maintenant.date()
        prevus = [
            e for e in db.evenements_proches(jours_avant=1, jours_apres=8)
            if debut.isoformat() <= (e.get("event_date") or "") <= fin.isoformat()
        ]
        if prevus:
            # Deja raconte depuis — en reponse a un message spontane, par
            # exemple : « pars de la pour lui demander » le ferait redemander.
            s = suivi.Suivi.charger(maintenant)
            ouverts = [e for e in prevus if not s.est_clos(e)]
            ecarte = ecarte or len(ouverts) < len(prevus)
            prevus = ouverts
    except Exception:  # noqa: BLE001
        prevus = []
    if prevus:
        lignes.append("Ce qui était prévu pour lui depuis :")
        for e in prevus[:3]:
            # Une date sans heure : libelle par jour. Passee par _quand, elle
            # tombait a minuit et un partiel de la veille devenait « cette nuit ».
            ecart = (fin - datetime.fromisoformat(e["event_date"]).date()).days
            jour = {0: "aujourd'hui", 1: "hier", 2: "avant-hier"}.get(ecart, f"il y a {ecart} jours")
            lignes.append(f"- {e['content']} ({jour})")

    if lignes:
        lignes.append(
            "Pars de là pour lui demander comment ça s'est passé, sauf s'il "
            "arrive avec autre chose en tête. Ne lui répète pas ses propres mots."
        )
    return "\n".join(lignes), ecarte


# Ecart maximal entre deux messages d'une meme rafale : la pause avant reponse
# (config.REPONSE_ATTENTE_MAX_S) plus une generation interrompue.
RAFALE_S = 300

# Une relance restee sans reponse plus longtemps que ca ne compte plus comme
# « le dernier echange ». En dessous, l'utilisateur est en train d'y repondre.
RELANCE_PERIMEE_S = 3600


def relances_perimees(historique: list[dict]) -> set[int]:
    """Indices des messages spontanes restes sans reponse, en fin de fil.

    Cas reel : entretien annonce la veille au soir, relance « salut, tout va
    bien ? » le matin, puis l'utilisateur ecrit « coucou » cinq heures plus tard. L'ecart
    etait mesure depuis la relance — consigne « meme journee », molle — et la
    derniere chose qu'elle voyait etait sa propre phrase : elle la recopiait 2
    fois sur 3, et ne parlait jamais de l'entretien (0/3)."""
    if not historique:
        return set()
    maintenant = datetime.now(timezone.utc)
    fin = _debut_rafale(historique) - 1
    indices = set()
    while fin >= 0 and historique[fin].get("role") == "assistant" and historique[fin].get("proactif"):
        d = _date(historique[fin])
        if d is None or (maintenant - d).total_seconds() < RELANCE_PERIMEE_S:
            break
        indices.add(fin)
        fin -= 1
    # Tout ou rien : si la plus recente est encore fraiche, il y repond.
    return indices


def _debut_rafale(historique: list[dict]) -> int:
    """Indice du premier des messages qu'il vient d'envoyer, ou la longueur
    du fil s'il ne finit pas par lui.

    Depuis la rafale, il peut en avoir envoye plusieurs avant qu'elle reponde.
    N'en sauter qu'un rendait « salut » puis « ca va ? » aveugles aux relances
    qui precedent. Mais seulement la rafale : un vieux message reste sans
    reponse (generation echouee) est un vrai echange."""
    debut = len(historique)
    if debut and historique[-1].get("role") == "user":
        debut -= 1
        while debut > 0 and historique[debut - 1].get("role") == "user":
            a, b = _date(historique[debut - 1]), _date(historique[debut])
            if not (a and b) or (b - a).total_seconds() > RAFALE_S:
                break
            debut -= 1
    return debut


def _dernier_vrai_echange(historique: list[dict], last_message_at: datetime) -> datetime:
    """Le dernier echange reel : avant ses messages spontanes de fin de fil,
    perimes ou non.

    L'ecart etait mesure depuis sa derniere relance des qu'elle avait moins
    d'une heure : revenir apres six jours en repondant a une relance de vingt
    minutes donnait « la conversation est encore chaude, ne redis pas
    bonjour ». La relance fraiche reste visible — il y repond — mais elle ne
    raccourcit plus le silence."""
    fin = _debut_rafale(historique) - 1
    j = fin
    while j >= 0 and historique[j].get("role") == "assistant" and historique[j].get("proactif"):
        j -= 1
    if j == fin:
        return last_message_at
    d = _date(historique[j]) if j >= 0 else None
    return d or last_message_at


def _depuis(passe: datetime, maintenant: datetime, delta_s: float) -> str:
    if delta_s < 3600:
        return f"il y a {max(1, int(delta_s // 60))} min"
    if delta_s < 48 * 3600:
        return f"il y a {int(delta_s // 3600)} h"
    return _quand(passe, maintenant)


def build(
    last_message_at: datetime | None,
    historique: list[dict] | None = None,
    consignes: bool = True,
) -> str:
    """`consignes=False` pour le tour de proactivite : l'ecart y est un
    constat, pas un ordre. Les consignes de reprise sont ecrites pour une
    reponse (« ton message DOIT lui demander ce qu'il a fait depuis ») : dans
    le tour, le modele les executait et voulait ecrire « qu'est-ce que tu as
    fait depuis hier ? » quatre fois sur six — mesure du 02/10/2026."""
    tz = _tz()
    now = datetime.now(tz)

    lines = [
        "## Contexte temporel",
        f"Nous sommes {JOURS[now.weekday()]} {now.day} {MOIS[now.month - 1]} "
        f"{now.year}, il est {now.hour:02d}h{now.minute:02d} ({_moment(now.hour)}).",
    ]

    if last_message_at is None:
        lines.append(
            "C'est le tout premier echange : vous ne vous etes jamais parle avant."
        )
    else:
        if last_message_at.tzinfo is None:
            last_message_at = last_message_at.replace(tzinfo=timezone.utc)
        if historique:
            last_message_at = _dernier_vrai_echange(historique, last_message_at)
        delta = (datetime.now(timezone.utc) - last_message_at).total_seconds()
        jours_cal = (now.date() - last_message_at.astimezone(tz).date()).days
        if not consignes:
            lines.append(f"Son dernier message : {_depuis(last_message_at, now, max(delta, 0))}.")
            lines.append("")
            lines.append(_energie(now.hour))
            return "\n".join(lines)
        # En pleine conversation, le sujet est deja sous ses yeux. Il ne sert
        # qu'apres une coupure, quand la consigne lui demande d'y revenir.
        rappel, ecarte = "", False
        if historique and delta >= 4 * 3600:
            rappel, ecarte = _rappel(historique, last_message_at, now)
        lines.append(_gap(max(delta, 0), jours_cal, rappel=bool(rappel), sujet_clos=ecarte))
        if rappel:
            lines.append(rappel)

    # L'humeur ne doit jamais etre annoncee, seulement colorer le ton.
    lines.append("")
    lines.append(_energie(now.hour))

    return "\n".join(lines)
