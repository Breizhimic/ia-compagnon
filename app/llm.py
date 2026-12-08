"""Client Ollama : /api/chat en streaming.

Le streaming n'est pas un detail cosmetique : la latence percue compte plus que
la latence reelle, et voir les mots arriver change completement la sensation de
conversation.
"""

import json
import logging
import re
from typing import AsyncIterator

import httpx

from . import config, memory, persona, style, time_context


log = logging.getLogger("compagnon.llm")


class OllamaError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# Mode raisonnement
# --------------------------------------------------------------------------
# Les modeles hybrides (Qwen3 et suivants) emettent leur raisonnement dans un
# bloc <think>...</think> avant la reponse. Dans une messagerie, ca
# s'afficherait tel quel dans la bulle. On le desactive cote API, et on filtre
# aussi le flux : la desactivation n'est pas garantie sur toutes les versions,
# et un modele peut produire ces balises comme du texte ordinaire.

OUVRANTE = "<think>"
FERMANTE = "</think>"


def nettoyer_thinking(texte: str) -> str:
    """Pour les appels non streames (extraction de faits, tour de reflexion)."""
    return re.sub(r"<think>.*?</think>", "", texte, flags=re.S).strip()


class FiltreThinking:
    """Retire les blocs de raisonnement au fil d'un flux streame.

    Le filtre retient les derniers caracteres tant qu'ils pourraient etre le
    debut d'une balise coupee entre deux fragments."""

    def __init__(self) -> None:
        self._tampon = ""
        self._dans_think = False

    def __call__(self, morceau: str) -> str:
        self._tampon += morceau
        sortie = []
        while self._tampon:
            if self._dans_think:
                fin = self._tampon.find(FERMANTE)
                if fin == -1:
                    # On jette le raisonnement, en gardant de quoi reconnaitre
                    # une balise fermante coupee en deux fragments.
                    self._tampon = self._tampon[-len(FERMANTE):]
                    break
                self._tampon = self._tampon[fin + len(FERMANTE):]
                self._dans_think = False
            else:
                debut = self._tampon.find(OUVRANTE)
                if debut == -1:
                    garde = len(OUVRANTE) - 1
                    if len(self._tampon) > garde:
                        sortie.append(self._tampon[:-garde])
                        self._tampon = self._tampon[-garde:]
                    break
                sortie.append(self._tampon[:debut])
                self._tampon = self._tampon[debut + len(OUVRANTE):]
                self._dans_think = True
        return "".join(sortie)

    def fin(self) -> str:
        """Vide le tampon en fin de flux."""
        if self._dans_think:
            return ""
        reste, self._tampon = self._tampon, ""
        return reste


# Place en toute fin du prompt systeme, ou l'effet de recence joue. La persona
# fait huit mille caracteres et ses regles d'ecriture sont en son milieu ; les
# trois qu'elle enfreint le plus sont donc rappelees juste avant qu'elle
# reponde. Volontairement tres court : un rappel long redeviendrait du bruit.
RAPPEL_FINAL = """## Avant de repondre

1. **Accentue.** « désolée », « ça », « très », « à », « déjà ». Jamais un
   message sans accents.
2. **Ne lui rends pas ses propres mots.** Apporte quelque chose qu'il n'a pas
   dit : un avis, une objection, une question précise.
3. **Une idée, une fois.** Ni deux fois dans ce message, ni une formule que tu
   viens d'employer.
4. **Tu n'as rien fait aujourd'hui** : pas de météo, pas d'activité, pas de
   journée à raconter."""


def bloc_media(description: str, kind: str | None) -> str:
    """Comment une photo arrive dans le contexte du modele conversationnel.

    Expose separement pour que scripts/scenarios.py mesure exactement ce que
    voit le modele en production, sans risque de divergence."""
    etiquette = "une video" if kind == "video" else "une photo"
    return f"[Il t'envoie {etiquette}. Ce qu'on y voit : {description}]"


def build_messages(
    history: list[dict],
    last_message_at,
    consigne: str | None = None,
    consigne_systeme: str | None = None,
) -> list[dict]:
    """System prompt (persona + temps + faits) suivi de l'historique recent."""
    # Ordre choisi pour le cache de prefixe d'Ollama : du plus stable au plus
    # volatil. La persona ne bouge qu'entre deux versions, les faits changent
    # rarement, le contexte temporel change a CHAQUE tour. Le placer en
    # dernier evite d'invalider les faits a chaque message — sans effet
    # aujourd'hui ou la memoire est vide, mais determinant quand elle sera
    # remplie, et plus encore en appel vocal ou la latence se voit.
    morceaux = [persona.text()]
    faits = memory.bloc_faits()
    if faits:
        morceaux.append(faits)
    morceaux.append(time_context.build(last_message_at, history))
    # Consigne permanente, par exemple « tu es au telephone ». Elle appartient
    # au prompt systeme : ajoutee en dernier message utilisateur, le modele y
    # repond au lieu de repondre a l'utilisateur — observe en appel, ou elle repetait
    # « je vais bien merci » quoi qu'on lui dise.
    if consigne_systeme:
        morceaux.append(consigne_systeme)
    morceaux.append(RAPPEL_FINAL)
    system = "\n\n".join(morceaux)
    msgs = [{"role": "system", "content": system}]
    perimees = time_context.relances_perimees(history)
    if perimees:
        # Ses relances restees sans reponse depuis plus d'une heure ne lui
        # sont plus montrees du tout. Laissees telles quelles, elle les
        # recopiait en reponse au « coucou » de l'utilisateur. Remplacees par une trace
        # (« tu lui avais ecrit spontanement, il n'avait pas repondu »), elle
        # comprenait qu'une question restait en suspens et la reposait :
        # mesure du 02/10/2026, retour apres six jours, 8 brouillons sur 20
        # redemandaient l'evaluation de japonais avec la trace, encore
        # plusieurs sans le nombre de relances, 1 sur 16 sans trace. La trace ne tenait
        # d'ailleurs que pour une ou deux relances : au-dela, le nettoyage de
        # l'historique la dedupliquait puis la vidait comme expression usee.
        # Le silence, lui, est dit par le contexte temporel, mesure depuis le
        # dernier vrai echange.
        history = [m for i, m in enumerate(history) if i not in perimees]
    if config.POST_TRAITEMENT_TIC:
        # Le modele recopie ses propres messages passes avant d'obeir a la
        # persona : historique neutre, tic 0/6 ; historique contenant ses
        # messages a tic, 6/6. On lui montre donc une copie nettoyee de ses
        # phrases-gabarit et de ses doublons. La base, elle, n'est pas touchee.
        history = style.nettoyer_historique(history)
    for m in history:
        if m["role"] not in ("user", "assistant"):
            continue
        contenu = m["content"] or ""
        # Le modele conversationnel est texte seul : une photo lui arrive sous
        # forme de description, produite une fois a l'envoi et conservee. Un
        # media reste donc evocable indefiniment dans l'historique.
        if m.get("media_description"):
            bloc = bloc_media(m["media_description"], m.get("media_kind"))
            contenu = f"{bloc}\n{contenu}".strip()
        if m.get("reply_to_content") and m["role"] == "user":
            # Il a repondu a un message precis, comme sur une messagerie. Sans
            # ce rappel, une reponse a un message ancien tombe hors contexte.
            qui = "ton message" if m.get("reply_to_role") == "assistant" else "son propre message"
            cite = " ".join(m["reply_to_content"].split())
            contenu = f"[Il répond à {qui} : « {cite} »]\n{contenu}".strip()
        if contenu:
            msgs.append({"role": m["role"], "content": contenu})

    # Consigne ponctuelle, par exemple au decrochage d'un appel. Elle n'est
    # jamais enregistree dans le journal : seule la reponse l'est.
    if consigne:
        msgs.append({"role": "user", "content": consigne})
    return msgs


def _payload(messages: list[dict], stream: bool, avec_think: bool = True) -> dict:
    p = {
        "model": config.MODEL,
        "messages": messages,
        "stream": stream,
        "keep_alive": config.KEEP_ALIVE,
        "options": {"num_ctx": config.NUM_CTX},
    }
    if avec_think and config.DESACTIVER_THINKING:
        p["think"] = False
    return p


async def stream_reply(
    history: list[dict],
    last_message_at,
    consigne: str | None = None,
    consigne_systeme: str | None = None,
) -> AsyncIterator[str]:
    """Yield les fragments de texte au fil de la generation."""
    messages = build_messages(history, last_message_at, consigne, consigne_systeme)
    filtre = FiltreThinking()

    timeout = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            for avec_think in (True, False):
                async with client.stream(
                    "POST",
                    f"{config.OLLAMA_HOST}/api/chat",
                    json=_payload(messages, True, avec_think),
                ) as resp:
                    if resp.status_code == 400 and avec_think:
                        # Certaines versions d'Ollama refusent le parametre
                        # "think" sur un modele qui ne raisonne pas : on
                        # rejoue sans, le filtre de flux suffit.
                        await resp.aread()
                        log.info("parametre think refuse, nouvel essai sans")
                        continue
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "replace")[:400]
                        raise OllamaError(
                            f"Ollama a repondu {resp.status_code}. "
                            f"Le modele '{config.MODEL}' est-il bien telecharge "
                            f"(`ollama pull {config.MODEL}`) ? Detail : {body}"
                        )
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if data.get("error"):
                            raise OllamaError(str(data["error"]))
                        chunk = (data.get("message") or {}).get("content", "")
                        if chunk:
                            visible = filtre(chunk)
                            if visible:
                                yield visible
                        if data.get("done"):
                            break
                    reste = filtre.fin()
                    if reste:
                        yield reste
                    return
    except httpx.ConnectError as exc:
        raise OllamaError(
            f"Impossible de joindre Ollama sur {config.OLLAMA_HOST}. "
            "Demarre-le (lance l'application Ollama ou `ollama serve`)."
        ) from exc
    except httpx.ReadTimeout as exc:
        raise OllamaError(
            "Ollama n'a rien renvoye dans le delai imparti. Le modele est "
            "peut-etre en cours de chargement en VRAM : reessaie."
        ) from exc


_PROMPT_TRADUCTION = """Traduis ce message en francais naturel et familier.

C'est une amie qui parle a l'oral : garde son ton, sa concision et son
registre. Ne commente pas, n'explique pas, ne mets pas de guillemets.
Retourne uniquement la traduction.

Message : {texte}"""


async def traduire_en_francais(texte: str) -> str:
    """Traduit une reponse orale pour le journal.

    Pendant un appel, Christina parle anglais — la voix de synthese y est bien
    plus naturelle. Mais le fil de conversation, lui, reste francais. La
    traduction tourne donc apres coup, hors du chemin de la parole : l'utilisateur
    entend la reponse immediatement, le texte francais arrive quelques
    secondes plus tard."""
    payload = {
        "model": config.MODEL,
        "messages": [{"role": "user", "content": _PROMPT_TRADUCTION.format(texte=texte)}],
        "stream": False,
        "keep_alive": config.KEEP_ALIVE,
        "think": False,
        "options": {"num_ctx": config.NUM_CTX, "temperature": 0.2},
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0)) as client:
        resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        if resp.status_code == 400:
            payload.pop("think")
            resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        resp.raise_for_status()
        brut = (resp.json().get("message") or {}).get("content", "")
    return nettoyer_thinking(brut).strip().strip('"')


_PROMPT_VERS_ANGLAIS = """Translate this message into natural, casual spoken English.

It is a friend talking on the phone: keep her tone, her bluntness and her
brevity. Do not comment, do not explain, do not add quotation marks. Return
only the translation.

Message: {texte}"""


async def traduire_en_anglais(texte: str) -> str:
    """Filet de securite quand Christina repond en francais pendant un appel.

    Sa voix de synthese lit alors le francais avec des regles anglaises, ce
    qui donne un accent inecoutable. Traduire coute environ une demi-seconde,
    bien moins que de rendre la reponse incomprehensible."""
    payload = {
        "model": config.MODEL,
        "messages": [{"role": "user", "content": _PROMPT_VERS_ANGLAIS.format(texte=texte)}],
        "stream": False,
        "keep_alive": config.KEEP_ALIVE,
        "think": False,
        "options": {"num_ctx": config.NUM_CTX, "temperature": 0.2},
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        if resp.status_code == 400:
            payload.pop("think")
            resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        resp.raise_for_status()
        brut = (resp.json().get("message") or {}).get("content", "")
    return nettoyer_thinking(brut).strip().strip('"')


async def health() -> dict:
    """Etat d'Ollama et presence du modele configure."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{config.OLLAMA_HOST}/api/tags")
            resp.raise_for_status()
            tags = resp.json().get("models", [])
    except Exception as exc:
        return {"ok": False, "detail": f"Ollama injoignable : {exc}", "models": []}

    names = [m.get("name", "") for m in tags]
    # Ollama nomme les modeles "famille:tag" ; on tolere l'absence de tag.
    present = any(n == config.MODEL or n.split(":")[0] == config.MODEL.split(":")[0] for n in names)
    return {
        "ok": present,
        "detail": (
            "ok"
            if present
            else f"Modele '{config.MODEL}' absent. Fais `ollama pull {config.MODEL}`."
        ),
        "models": names,
    }
