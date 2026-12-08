"""Memoire : extraction de faits et injection dans le contexte.

Deux principes du suivi de projet gouvernent ce module :

1. Le log brut des messages est la source de verite. Les faits ci-dessous sont
   un index derive, entierement reconstructible en rejouant l'extraction.
2. L'extraction ne tourne JAMAIS dans le chemin de la requete. Un aller-retour
   LLM supplementaire avant de repondre doublerait la latence percue, ce qui se
   sent immediatement dans une conversation.

A l'echelle d'un seul utilisateur, tous les faits actifs tiennent dans le
contexte : on les injecte tous plutot que d'aller en chercher quelques-uns par
similarite. La recherche (FTS5, cote db) ne sert qu'a retrouver un vieil
echange precis.
"""

import json
import logging
import re
from datetime import datetime, timedelta

import httpx

from . import config, db, time_context

log = logging.getLogger("compagnon.memoire")

MAX_FAITS_CONTEXTE = 80

KINDS = ("projet", "gout", "personne", "evenement", "habitude", "travail", "autre")

_PROMPT = """Tu extrais des faits durables sur une personne, a partir d'un extrait de conversation.

Date du jour : {aujourdhui}
Reperes pour convertir les dates relatives :
{reperes}

Faits deja connus (ne les repete pas) :
{connus}

Extrait de conversation :
Lui : {message_user}
Elle : {message_assistant}

Retourne UNIQUEMENT un tableau JSON, sans texte autour. Chaque element :
{{"content": "le fait, une phrase courte a la troisieme personne", "sujet": "lui ou elle", "kind": "un parmi projet|gout|personne|evenement|habitude|travail|autre", "event_date": "AAAA-MM-JJ ou null"}}

Regles :
- Uniquement ce qui reste vrai dans plusieurs semaines : projets, gouts, relations, habitudes, travail, evenements dates.
- Rien de jetable : meteo du jour, bonjour, logistique immediate, ce qu'il fait la tout de suite.
- sujet vaut "lui" dans la grande majorite des cas.
- sujet vaut "elle" UNIQUEMENT si elle exprime un gout ou un avis personnel durable qui lui appartient ("j'adore ce groupe", "je deteste les films longs"). Jamais pour une reaction passagere ni pour un avis sur ce qu'il raconte.
- event_date UNIQUEMENT pour un rendez-vous ou un evenement precis situe a une date ("entretien jeudi prochain", "depart le 12"). Utilise les reperes ci-dessus pour convertir.
- event_date doit valoir null pour tout le reste : une habitude, un gout, un projet en cours, une personne, un travail n'ont PAS de date.
- Si rien ne merite d'etre retenu, retourne exactement : []
"""


def _reperes_dates() -> str:
    """Un modele local calcule tres mal "jeudi prochain". On lui donne la
    table de conversion plutot que de lui demander de la deduire."""
    jours = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
    aujourdhui = datetime.now()
    lignes = [f"- aujourd'hui = {jours[aujourdhui.weekday()]} {aujourdhui:%Y-%m-%d}"]
    for delta in range(1, 15):
        jour = aujourdhui + timedelta(days=delta)
        etiquette = "demain" if delta == 1 else f"dans {delta} jours"
        lignes.append(f"- {etiquette} = {jours[jour.weekday()]} {jour:%Y-%m-%d}")
    return "\n".join(lignes)


def amorcer_gouts() -> int:
    """Charge les gouts initiaux de Christina, une seule fois.

    Ils vivent en memoire plutot que dans la persona : ainsi ils ont la meme
    stabilite qu'un souvenir, elle ne les reinterprete pas a chaque echange, et
    ils peuvent s'enrichir quand elle en exprime un nouveau. Verrouilles, pour
    que l'extraction automatique ne les efface pas.

    Rien a voir avec un amorcage de la memoire sur l'utilisateur, ecarte : ce qu'elle
    sait de lui doit se construire par le dialogue, uniquement."""
    if db.get_facts(active_only=False, limit=1, sujet="christina"):
        return 0

    fichier = config.PERSONA_DIR / "gouts-initiaux.md"
    if not fichier.exists():
        return 0

    n = 0
    for ligne in fichier.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne.startswith("- "):
            continue
        db.add_fact(
            content=ligne[2:].strip(), kind="gout",
            sujet="christina", verrouille=True,
        )
        n += 1
    if n:
        log.info("%d gout(s) initiaux charges pour Christina", n)
    return n


def bloc_faits(evenements_passes: bool = True) -> str:
    """Ce qu'elle sait de lui, et ce qu'elle est elle-meme.

    Les evenements passes restent des souvenirs, sous leur propre titre : sous
    « Evenements situes dans le temps », une evaluation du 22 se lisait encore
    comme a venir dix jours plus tard. Le tour de proactivite s'en passe
    (`evenements_passes=False`) : un souvenir n'est pas une raison d'ecrire."""
    blocs = []

    siens = db.get_facts(active_only=True, limit=60, sujet="christina")
    if siens:
        blocs.append(
            "## Tes gouts et tes avis\n"
            "Ils sont a toi et ils ne bougent pas d'une conversation a "
            "l'autre. Tu peux en decouvrir de nouveaux, jamais contredire "
            "ceux-la.\n"
            + "\n".join(f"- {f['content']}" for f in siens)
        )

    faits = db.get_facts(active_only=True, limit=MAX_FAITS_CONTEXTE, sujet="ewen")
    if faits:
        lignes = ["## Ce que tu sais de lui"]
        dates = [f for f in faits if f["event_date"]]
        autres = [f for f in faits if not f["event_date"]]

        for f in autres:
            lignes.append(f"- {f['content']}")

        # Celui du jour a son propre titre : le soir, « a venir » serait faux.
        aujourdhui = datetime.now(time_context._tz()).date().isoformat()
        for titre, groupe in (
            ("Evenements a venir :", [f for f in dates if f["event_date"] > aujourdhui]),
            ("Aujourd'hui :", [f for f in dates if f["event_date"] == aujourdhui]),
            ("Evenements passes :", [
                f for f in dates if f["event_date"] < aujourdhui and evenements_passes
            ]),
        ):
            if groupe:
                lignes.append("")
                lignes.append(titre)
                for f in sorted(groupe, key=lambda x: x["event_date"]):
                    lignes.append(f"- {f['event_date']} : {f['content']}")
        blocs.append("\n".join(lignes))

    return "\n\n".join(blocs)


def _extraire_json(texte: str) -> list:
    """Les modeles locaux encadrent volontiers le JSON de bavardage ou de
    balises markdown : on va chercher le premier tableau plausible."""
    texte = re.sub(r"```(?:json)?", "", texte).strip()
    debut = texte.find("[")
    fin = texte.rfind("]")
    if debut == -1 or fin == -1 or fin < debut:
        return []
    try:
        donnees = json.loads(texte[debut : fin + 1])
    except json.JSONDecodeError:
        return []
    return donnees if isinstance(donnees, list) else []


def _valider(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    contenu = str(item.get("content") or "").strip()
    if len(contenu) < 3 or len(contenu) > 300:
        return None

    kind = str(item.get("kind") or "autre").strip().lower()
    if kind not in KINDS:
        kind = "autre"

    date_evt = item.get("event_date")
    if date_evt in (None, "", "null"):
        date_evt = None
    else:
        date_evt = str(date_evt).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_evt):
            date_evt = None

    sujet = "christina" if str(item.get("sujet") or "lui").strip().lower() in (
        "elle", "christina", "her", "she"
    ) else "ewen"

    return {
        "content": contenu, "kind": kind,
        "event_date": date_evt if sujet == "ewen" else None,
        "sujet": sujet,
    }


async def extraire_faits(
    message_user: str, message_assistant: str, source_msg_id: int | None = None
) -> list[dict]:
    """Analyse un echange et enregistre les faits nouveaux. Appele en tache de
    fond : toute erreur est journalisee et avalee, jamais remontee a la
    conversation."""
    connus = db.get_facts(active_only=True, limit=200)
    liste_connus = "\n".join(f"- {f['content']}" for f in connus) or "(aucun)"

    prompt = _PROMPT.format(
        aujourdhui=datetime.now().strftime("%Y-%m-%d"),
        reperes=_reperes_dates(),
        connus=liste_connus,
        message_user=message_user[:2000],
        message_assistant=message_assistant[:2000],
    )

    payload = {
        "model": config.MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "keep_alive": config.KEEP_ALIVE,
        # Temperature basse : on veut une extraction reguliere, pas creative.
        "options": {"num_ctx": config.NUM_CTX, "temperature": 0.1},
    }

    # Import tardif : llm importe deja memory, l'importer en tete creerait un
    # cycle.
    from .llm import nettoyer_thinking

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0)) as client:
            resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
            resp.raise_for_status()
            brut = nettoyer_thinking(
                (resp.json().get("message") or {}).get("content", "")
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("extraction impossible : %s", exc)
        return []

    deja = db.fact_contents(active_only=False)
    nouveaux = []
    for item in _extraire_json(brut):
        valide = _valider(item)
        if not valide:
            continue
        if valide["content"].strip().lower() in deja:
            continue
        deja.add(valide["content"].strip().lower())
        nouveaux.append(
            db.add_fact(
                content=valide["content"],
                kind=valide["kind"],
                source_msg_id=source_msg_id,
                event_date=valide["event_date"],
                sujet=valide["sujet"],
            )
        )

    if nouveaux:
        log.info("%d fait(s) appris : %s", len(nouveaux),
                 " | ".join(f["content"][:60] for f in nouveaux))
    return nouveaux
