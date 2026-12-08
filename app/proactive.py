"""Proactivite : le tour de reflexion qui decide si Christina ecrit d'elle-meme.

C'est ce qui separe un proche d'un chatbot. C'est aussi ce qui devient
insupportable en trois jours si on le lache sans garde-fous.

Deux precautions structurent ce module :

1. **Les garde-fous sont verifies avant d'appeler le modele.** Cap journalier,
   conversation en cours, backoff : tout ce qui peut conclure "non" sans
   generation le fait, ce qui evite de mobiliser le GPU pour rien.

2. **Le silence doit etre un resultat acceptable.** Le biais naturel d'un LLM
   est de toujours trouver quelque chose a dire. Le prompt le dit explicitement
   et donne des exemples de situations ou il ne faut pas ecrire.

Toutes les decisions sont journalisees, y compris les non-envois : c'est le
seul moyen de regler le comportement au lieu de le deviner.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, time, timedelta, timezone

import httpx

from . import config, db, gpu, memory, persona, style, suivi, time_context
from .hub import hub

log = logging.getLogger("compagnon.proactif")

DECLENCHEURS = {
    "evenement_date": "un evenement date dont tu voulais savoir comment il s'est passe",
    "en_suspens": "quelque chose reste en suspens dans votre derniere conversation",
    "projet_oublie": "un projet dont il a parle il y a longtemps et jamais reparle depuis",
    "silence_inhabituel": "un silence inhabituel par rapport a son rythme normal",
}

_PROMPT = """{persona}

{temps}

{faits}

## Ta tache maintenant

Tu n'es pas en train de repondre a un message. Tu te demandes simplement si tu
as une raison d'ecrire a l'utilisateur de toi-meme, la, maintenant.

Raisons valables :
{declencheurs}

Evenements dates a suivre :
{evenements}

Derniers echanges (du plus ancien au plus recent) :
{historique}

Tes derniers messages spontanes, sur sept jours :
{journal}

**Le silence est la bonne reponse la plupart du temps.** N'ecris que si tu as
une vraie raison, precise, rattachee a quelque chose de concret. N'ecris pas
pour prendre des nouvelles en general, pour dire bonjour, pour meubler, ni pour
revenir sur un sujet dont tu lui as deja parle d'elle-meme. S'il t'a deja
raconte comment s'est passe un evenement, il est clos : n'y reviens pas.

Retourne UNIQUEMENT un objet JSON, sans texte autour :
{{"ecrire": true/false, "declencheur": "evenement_date|en_suspens|projet_oublie|silence_inhabituel|aucun", "raison": "une phrase expliquant ta decision", "message": "le message a envoyer, ou une chaine vide si tu n'ecris pas"}}

Si tu ecris, le message doit sonner comme toi : court, naturel, sans formule
d'ouverture ceremonieuse, et rattache a la raison precise qui te fait ecrire.
"""


# --------------------------------------------------------------------------
# Garde-fous
# --------------------------------------------------------------------------

def _parse_heure(valeur: str) -> time | None:
    if not valeur:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", valeur)
    if not m:
        return None
    h, mn = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mn <= 59):
        return None
    return time(h, mn)


def en_heures_de_silence(maintenant: datetime) -> bool:
    debut = _parse_heure(config.PROACTIF_SILENCE_DEBUT)
    fin = _parse_heure(config.PROACTIF_SILENCE_FIN)
    if debut is None or fin is None:
        return False
    h = maintenant.time()
    if debut <= fin:
        return debut <= h < fin
    # Plage a cheval sur minuit (23:00 -> 08:00)
    return h >= debut or h < fin


def _minuit_local_utc(maintenant_local: datetime) -> str:
    minuit = maintenant_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return minuit.astimezone(timezone.utc).isoformat(timespec="seconds")


def _sans_reponse() -> int:
    """Nombre de messages spontanes consecutifs restes sans reponse."""
    return db.proactifs_sans_reponse()


def verifier_garde_fous() -> tuple[bool, str]:
    """(autorise, raison). Aucune generation n'est lancee si c'est non."""
    maintenant = datetime.now(time_context._tz())

    if not config.PROACTIF_ACTIF:
        return False, "proactivite desactivee"

    if en_heures_de_silence(maintenant):
        return False, "heures de silence"

    envoyes = db.proactive_envoyes_depuis(_minuit_local_utc(maintenant))
    if envoyes >= config.PROACTIF_MAX_PAR_JOUR:
        return False, f"plafond journalier atteint ({envoyes}/{config.PROACTIF_MAX_PAR_JOUR})"

    dernier = db.last_message_at()
    if dernier is not None:
        ecart = (datetime.now(timezone.utc) - dernier).total_seconds() / 60
        if ecart < config.PROACTIF_ECART_MIN_MIN:
            return False, f"conversation en cours (dernier message il y a {int(ecart)} min)"

    non_repondus = _sans_reponse()
    if non_repondus >= config.PROACTIF_MAX_SANS_REPONSE:
        return False, f"{non_repondus} message(s) spontane(s) sans reponse : on se tait"

    if non_repondus > 0:
        # Espacement croissant : 6 h, puis 24 h.
        dernier_env = db.dernier_proactif_envoye()
        if dernier_env:
            depuis = (
                datetime.now(timezone.utc)
                - datetime.fromisoformat(dernier_env["created_at"])
            ).total_seconds() / 3600
            requis = 6 * (2 ** (non_repondus - 1))
            if depuis < requis:
                return False, (
                    f"backoff : {non_repondus} sans reponse, "
                    f"{depuis:.1f} h ecoulees sur {requis} h requises"
                )

    return True, "ok"


# --------------------------------------------------------------------------
# Tour de reflexion
# --------------------------------------------------------------------------

def _historique_texte(limite: int = 12) -> str:
    """Les derniers echanges, tels que le tour de reflexion doit les voir.

    Le texte de ses messages spontanes est **masque**. En production, quatre
    relances d'affilee disaient « t'etais passe ou ? » : chaque tour voyait les
    precedentes et les recopiait. Elle a besoin de savoir qu'elle a deja relance
    et quand, pas de relire la formule. Ses reponses ordinaires passent par le
    meme nettoyage que la conversation (phrases-gabarit et doublons retires)."""
    msgs = style.nettoyer_historique(db.get_recent(limite))
    if not msgs:
        return "(aucun echange pour l'instant)"
    lignes = []
    for m in msgs:
        quand = m["created_at"][:16]
        if m["role"] == "user":
            lignes.append(f"Lui ({quand}) : {m['content'][:400]}")
        elif m.get("proactif"):
            lignes.append(f"Toi ({quand}) : [tu lui avais ecrit spontanement]")
        else:
            lignes.append(f"Toi ({quand}) : {m['content'][:400]}")
    return "\n".join(lignes)


def motif_de_retenue(message: str, declencheur: str | None) -> str | None:
    """Pourquoi ne pas envoyer ce message spontane, ou None.

    Deux garde-fous durs, independants du modele : la formulation deja
    employee, et le sujet deja aborde (`suivi`)."""
    doublon = formulation_deja_employee(message)
    if doublon:
        return f"formulation trop proche d'un message deja envoye ({doublon[:60]!r})"
    return suivi.Suivi.charger().retenue(message, declencheur)


def formulation_deja_employee(message: str) -> str | None:
    """Le message propose ressemble-t-il a l'un de ses derniers messages ?

    Garde-fou dur, independant du modele : masquer les relances dans le prompt
    reduit la copie, il ne la rend pas impossible. Et pour un message
    spontane, se taire est toujours une issue acceptable — l'inverse d'une
    reponse, qu'on ne peut pas laisser sans suite."""
    siens = [
        m["content"] for m in db.get_recent(60)
        if m["role"] == "assistant" and (m.get("content") or "").strip()
    ][-8:]
    for ancien in reversed(siens):
        if style.trop_proche(message, ancien):
            return ancien
    return None


def _evenements_texte(s: suivi.Suivi) -> str:
    """Met les evenements dates sous le nez du modele plutot que de compter
    sur lui pour les repecher dans la liste des faits. Sans ca, le declencheur
    le plus convaincant du projet passe a la trappe.

    Seulement ceux qu'elle peut suivre maintenant : une fois la veille ou le
    jour meme, une fois apres (`suivi`). L'ancienne liste gardait chaque
    evenement trois jours apres sa date avec la mention « tu ne lui as pas
    encore demande comment ca s'est passe », vraie ou non."""
    lignes = []
    for f, ecart in s.ouverts():
        if ecart < 0:
            quand = "c'est demain"
        elif ecart == 0:
            quand = "c'est aujourd'hui"
        else:
            quand = f"c'etait il y a {ecart} jour(s)"
        lignes.append(f"- {f['content']} ({f['event_date']}) : {quand}")
    return "\n".join(lignes) or "(aucun)"


def _journal_texte(s: suivi.Suivi, limite: int = 5) -> str:
    """Le sujet de ses derniers messages spontanes, et s'il a repondu.

    Ni leur texte — elle recopiait la formule — ni la raison qu'elle s'etait
    donnee : « l'evaluation en japonais du 22 est un evenement cle non clos »
    est revenue mot pour mot pendant huit jours, chaque tour relisant la
    justification du precedent et la reprenant a son compte."""
    tz = s.maintenant.tzinfo
    aujourdhui = s.maintenant.date()
    recul = s.maintenant - timedelta(days=7)
    envois = [e for e in s.envois if e["at"] >= recul][-limite:]
    if not envois:
        return "(aucun)"
    lignes = []
    for e in envois:
        quand = e["at"].astimezone(tz).strftime("%d/%m %H:%M")
        # Un evenement passe n'est pas nomme : quatre lignes « au sujet de :
        # evaluation de japonais » le remettaient sous ses yeux a chaque tour.
        libelles = []
        for f in s.sujets(e):
            d = suivi.date_evenement(f)
            libelle = "un evenement deja passe" if d and d < aujourdhui else f["content"]
            if libelle not in libelles:
                libelles.append(libelle)
        sujets = " ; ".join(libelles[:2]) or "rien de precis, des nouvelles"
        reponse = "il a repondu" if s.a_repondu(e) else "sans reponse"
        lignes.append(f"- {quand}, au sujet de : {sujets} — {reponse}")
    return "\n".join(lignes)


def _extraire_objet(texte: str) -> dict | None:
    texte = re.sub(r"```(?:json)?", "", texte).strip()
    debut, fin = texte.find("{"), texte.rfind("}")
    if debut == -1 or fin == -1 or fin < debut:
        return None
    try:
        obj = json.loads(texte[debut : fin + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


async def tour_de_reflexion() -> dict:
    """Demande au modele s'il y a lieu d'ecrire. Retourne la decision."""
    s = suivi.Suivi.charger()
    prompt = _PROMPT.format(
        persona=persona.text(),
        # Depuis son dernier message a lui : les siens, restes sans reponse,
        # ne sont pas un echange.
        temps=time_context.build(db.last_user_message_at(), consignes=False),
        # Sans les evenements passes : ceux qu'elle peut encore suivre sont
        # dans la liste dediee, les autres ne sont plus une raison d'ecrire.
        faits=memory.bloc_faits(evenements_passes=False)
        or "(tu ne sais encore rien de lui)",
        declencheurs="\n".join(f"- {v}" for v in DECLENCHEURS.values()),
        evenements=_evenements_texte(s),
        historique=_historique_texte(),
        journal=_journal_texte(s),
    )

    payload = {
        "model": config.MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        # Zero, et non les trente minutes d'une conversation : un tour a lieu
        # toutes les demi-heures et se conclut presque toujours par un
        # silence. Avec le delai habituel, chaque tour relancait le compteur
        # et le modele ne quittait plus jamais la VRAM — neuf Go immobilises
        # en permanence pour reflechir quinze secondes par heure.
        "keep_alive": 0,
        "options": {"num_ctx": config.NUM_CTX, "temperature": 0.6},
    }

    from .llm import nettoyer_thinking

    async with httpx.AsyncClient(timeout=httpx.Timeout(240.0)) as client:
        resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        resp.raise_for_status()
        brut = nettoyer_thinking((resp.json().get("message") or {}).get("content", ""))

    obj = _extraire_objet(brut) or {}
    message = str(obj.get("message") or "").strip()
    ecrire = bool(obj.get("ecrire")) and len(message) > 0
    declencheur = str(obj.get("declencheur") or "aucun")
    if declencheur not in DECLENCHEURS and declencheur != "aucun":
        declencheur = "aucun"

    return {
        "ecrire": ecrire,
        "declencheur": declencheur,
        "raison": str(obj.get("raison") or "")[:300],
        "message": message,
    }


async def envoyer(message: str, declencheur: str, raison: str) -> dict:
    """Persiste le message spontane, le diffuse aux appareils connectes et
    envoie une notification push."""
    from . import push  # import tardif : evite un cycle a l'import du module

    row = db.add_message(
        role="assistant",
        content=message,
        persona_version=persona.version(),
        model=config.MODEL,
        proactif=True,
    )
    db.log_proactive(True, declencheur, raison, row["id"])

    await hub.broadcast({"type": "message", "message": row})
    await push.envoyer_a_tous(titre="Christina", corps=message, msg_id=row["id"])

    log.info("message spontane envoye (%s) : %s", declencheur, message[:80])
    return row


async def cycle() -> None:
    """Un tour complet : garde-fous, puis reflexion si autorise."""
    autorise, raison = verifier_garde_fous()
    if not autorise:
        db.log_proactive(False, None, raison)
        log.debug("pas d'envoi : %s", raison)
        return

    # La carte est partagee avec le reste de la machine. Si une autre
    # application la travaille — un jeu, un rendu — on ne lui dispute pas neuf
    # Go pour un tour qui se conclura tres probablement par un silence. Le
    # declenchement manuel, lui, passe outre : c'est une demande explicite.
    prise, detail = await gpu.carte_prise()
    if prise:
        db.log_proactive(False, None, f"GPU occupe ({detail})")
        log.info("tour saute : %s", detail)
        return

    ecrit = False
    # Une seule generation a la fois : le GPU ne tient qu'un modele.
    async with hub.generation_lock:
        try:
            decision = await tour_de_reflexion()
        except Exception as exc:  # noqa: BLE001
            # Le type compte autant que le message : un ReadTimeout d'httpx a
            # un str() vide, et le journal disait seulement "echec :".
            detail = f"{type(exc).__name__}: {exc}".strip(": ")
            db.log_proactive(False, None, f"echec du tour de reflexion ({detail})")
            log.warning("tour de reflexion echoue : %s", detail)
            return

        if not decision["ecrire"]:
            db.log_proactive(False, decision["declencheur"], decision["raison"])
            log.info("elle choisit de se taire : %s", decision["raison"][:120])
            return

        raison = motif_de_retenue(decision["message"], decision["declencheur"])
        if raison:
            db.log_proactive(False, decision["declencheur"], raison)
            log.info("relance retenue, %s : %r", raison, decision["message"][:80])
            return

        await envoyer(decision["message"], decision["declencheur"], decision["raison"])
        ecrit = True

    if ecrit:
        # Elle vient d'ecrire, la notification part : l'utilisateur peut repondre dans
        # la minute. Le tour ayant rendu la VRAM, on recharge en fond plutot
        # que de lui faire attendre le chargement sur sa premiere reponse.
        await gpu.prechauffer()


async def boucle() -> None:
    """Tache de fond lancee au demarrage du backend."""
    intervalle = max(config.PROACTIF_INTERVALLE_MIN, 1) * 60
    log.info(
        "proactivite %s (tour toutes les %d min, max %d/jour%s)",
        "active" if config.PROACTIF_ACTIF else "desactivee",
        config.PROACTIF_INTERVALLE_MIN,
        config.PROACTIF_MAX_PAR_JOUR,
        ", heures de silence "
        f"{config.PROACTIF_SILENCE_DEBUT}-{config.PROACTIF_SILENCE_FIN}"
        if config.PROACTIF_SILENCE_DEBUT and config.PROACTIF_SILENCE_FIN
        else ", sans heures de silence",
    )
    # On laisse le backend finir de demarrer avant le premier tour.
    await asyncio.sleep(60)
    while True:
        try:
            await cycle()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("erreur dans la boucle de proactivite")
        await asyncio.sleep(intervalle)
