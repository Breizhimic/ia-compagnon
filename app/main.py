"""Backend FastAPI — Phase 1.

Points structurants :
- SQLite est la source de verite ; l'id auto-incremente sert de curseur de synchro.
- Tout evenement est diffuse a toutes les connexions : PC et mobile voient la
  meme conversation en direct.
- A la reconnexion, le client redemande "tout ce qui a un id > N" : aucun
  message perdu quand le reseau mobile coupe.
"""

import asyncio
import json
import time
import logging
import uuid
from pathlib import Path

from fastapi import (
    Depends, FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    auth, config, db, gpu, llm, memory, persona, proactive, push, style, suivi,
    vision, voice_ws,
)
from .hub import hub

def _configurer_logs() -> None:
    """Console, et fichier tournant quand il y en a un de configure.

    Lance par le Planificateur de taches, le backend n'a pas de console : sans
    fichier, la moindre panne au demarrage de session serait invisible. Cinq
    fichiers d'un mega-octet suffisent largement a couvrir plusieurs jours."""
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s | %(message)s", datefmt="%H:%M:%S"
    )
    racine = logging.getLogger()
    racine.setLevel(logging.INFO)

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    racine.addHandler(console)

    # httpx journalise chaque requete en INFO. Le veilleur interroge Ollama
    # deux fois par minute : sans ca, le journal du backend est illisible.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if not config.LOG_FICHIER:
        return
    from logging.handlers import RotatingFileHandler

    config.LOG_FICHIER.parent.mkdir(parents=True, exist_ok=True)
    fichier = RotatingFileHandler(
        config.LOG_FICHIER, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    fichier.setFormatter(fmt)
    racine.addHandler(fichier)


_configurer_logs()
log = logging.getLogger("compagnon")

_tasks: set[asyncio.Task] = set()


async def lifespan(app: FastAPI):
    problems = config.check()
    if problems:
        raise RuntimeError(
            "Configuration incomplete :\n  - " + "\n  - ".join(problems)
        )
    db.init()
    version, _ = persona.load()
    log.info("base : %s (%d messages)", config.DB_PATH, db.count())
    log.info("persona : %s", version)
    log.info("modele : %s sur %s", config.MODEL, config.OLLAMA_HOST)
    health = await llm.health()
    if not health["ok"]:
        log.warning("Ollama : %s", health["detail"])
    memory.amorcer_gouts()
    log.info(
        "faits connus : %d sur lui, %d gouts a elle",
        len(db.get_facts(sujet="ewen")), len(db.get_facts(sujet="christina")),
    )
    log.info("push : %s", "configure" if push.configure() else "non configure")
    log.info("ecoute sur http://%s:%d", config.HOST, config.PORT)

    boucles = [
        asyncio.create_task(proactive.boucle()),
        asyncio.create_task(gpu.boucle()),
    ]
    try:
        yield
    finally:
        for tache in boucles:
            tache.cancel()
        for tache in boucles:
            try:
                await tache
            except asyncio.CancelledError:
                pass
        db.close()


app = FastAPI(title="IA Compagnon", lifespan=lifespan)


@app.middleware("http")
async def no_cache_static(request, call_next):
    """Le client evolue a chaque phase, et Safari sur iOS cache tres
    agressivement : sans ca, une correction du CSS ou du JS peut ne jamais
    atteindre le telephone sans vider le cache a la main."""
    response = await call_next(request)
    if request.url.path.startswith("/static") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


if config.WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=config.WEB_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(config.WEB_DIR / "index.html")


@app.get("/sw.js")
async def service_worker():
    """Servi depuis la racine et non depuis /static : la portee d'un service
    worker est limitee au repertoire d'ou il est servi, et il doit couvrir
    toute l'application."""
    return FileResponse(
        config.WEB_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/api/ping")
async def ping():
    """Sans auth : sert juste a verifier que le backend repond."""
    return {"status": "ok"}


async def _etat_gpu() -> dict:
    """De quoi verifier d'un coup d'oeil qui occupe la carte."""
    mesure = gpu.vram()
    if mesure is None:
        return {"disponible": False}
    occupe, total = mesure

    # Import tardif : app.voice tire numpy et les DLL CUDA, on ne les charge
    # pas au demarrage pour une route de diagnostic.
    from . import voice

    prise, detail = await gpu.carte_prise()
    return {
        "disponible": True,
        "occupe_mo": occupe,
        "total_mo": total,
        "modele_mo": await gpu.vram_ollama_mo(),
        "vocal_mo": voice.vram_estimee_mo() if config.VOIX_ACTIVE else 0,
        "carte_prise": prise,
        "detail": detail,
    }


@app.get("/api/health", dependencies=[Depends(auth.require_auth)])
async def health():
    ollama = await llm.health()
    return {
        "ok": ollama["ok"],
        "ollama": ollama,
        "model": config.MODEL,
        "persona_version": persona.version(),
        "messages": db.count(),
        "max_id": db.max_id(),
        "connected_clients": hub.count,
        "gpu": await _etat_gpu(),
    }


def _fetch_since(after_id: int, initial_limit: int = 200) -> list[dict]:
    """after_id=0 (nouvel onglet) : les N derniers messages.
    after_id>0 (reconnexion) : tout ce qui a ete manque, dans l'ordre."""
    if after_id <= 0:
        return db.get_recent(initial_limit)
    return db.get_after(after_id)


@app.get("/api/history", dependencies=[Depends(auth.require_auth)])
async def history(after_id: int = 0, limit: int = 200):
    return {"messages": _fetch_since(after_id, limit), "max_id": db.max_id()}


# --------------------------------------------------------------------------
# Photos et videos
# --------------------------------------------------------------------------

# Descriptions en cours : permet d'attendre la fin de l'analyse si l'utilisateur envoie
# son message avant qu'elle soit terminee.
_descriptions: dict[int, asyncio.Task] = {}

TYPES_IMAGE = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/heic"}
TYPES_VIDEO = {"video/mp4", "video/quicktime", "video/webm", "video/x-matroska"}


async def _decrire_media(media_id: int, chemin: Path, kind: str) -> None:
    """Le modele vision et le modele conversationnel se disputent la VRAM :
    l'analyse passe donc par le meme verrou que les generations."""
    async with hub.generation_lock:
        try:
            description = await vision.decrire(chemin, kind)
            db.set_media_description(media_id, description)
            log.info("media %d decrit (%d signes)", media_id, len(description))
        except vision.VisionError as exc:
            db.set_media_erreur(media_id, str(exc))
            log.warning("description du media %d impossible : %s", media_id, exc)
        except Exception as exc:  # noqa: BLE001
            db.set_media_erreur(media_id, str(exc))
            log.exception("erreur inattendue en decrivant le media %d", media_id)


@app.post("/api/media", dependencies=[Depends(auth.require_auth)])
async def envoyer_media(fichier: UploadFile = File(...)):
    mime = (fichier.content_type or "").lower()
    if mime in TYPES_IMAGE:
        kind = "image"
    elif mime in TYPES_VIDEO:
        kind = "video"
    else:
        raise HTTPException(status_code=415, detail=f"Type non gere : {mime or 'inconnu'}")

    if kind == "video" and not vision.ffmpeg_disponible():
        raise HTTPException(
            status_code=503,
            detail="ffmpeg est requis pour les videos. Installe-le "
                   "(winget install Gyan.FFmpeg) puis relance le backend.",
        )

    contenu = await fichier.read()
    taille_mo = len(contenu) / 1_048_576
    if taille_mo > config.MEDIA_MAX_MO:
        raise HTTPException(
            status_code=413,
            detail=f"Fichier trop lourd ({taille_mo:.1f} Mo, max {config.MEDIA_MAX_MO} Mo)",
        )

    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    suffixe = Path(fichier.filename or "").suffix[:10] or (
        ".jpg" if kind == "image" else ".mp4"
    )
    nom = f"{uuid.uuid4().hex}{suffixe}"
    (config.MEDIA_DIR / nom).write_bytes(contenu)

    media = db.add_media(nom, kind, mime, len(contenu))

    tache = asyncio.create_task(
        _decrire_media(media["id"], config.MEDIA_DIR / nom, kind)
    )
    _descriptions[media["id"]] = tache
    tache.add_done_callback(lambda _t, mid=media["id"]: _descriptions.pop(mid, None))

    return {"id": media["id"], "kind": kind, "etat": "en_cours"}


@app.get("/api/media/{media_id}", dependencies=[Depends(auth.require_auth)])
async def lire_media(media_id: int):
    media = db.get_media(media_id)
    if not media:
        raise HTTPException(status_code=404, detail="Media introuvable")
    chemin = config.MEDIA_DIR / media["fichier"]
    if not chemin.exists():
        raise HTTPException(status_code=404, detail="Fichier manquant sur le disque")
    return FileResponse(chemin, media_type=media["mime"] or "application/octet-stream")


@app.get("/api/media/{media_id}/etat", dependencies=[Depends(auth.require_auth)])
async def etat_media(media_id: int):
    media = db.get_media(media_id)
    if not media:
        raise HTTPException(status_code=404, detail="Media introuvable")
    return {
        "id": media["id"],
        "kind": media["kind"],
        "etat": media["etat"],
        "description": media["description"],
        "erreur": media["erreur"],
    }


# --------------------------------------------------------------------------
# Ce qu'elle sait de moi
# --------------------------------------------------------------------------

@app.get("/api/facts", dependencies=[Depends(auth.require_auth)])
async def lister_faits(tous: bool = False, sujet: str | None = None):
    """sujet absent = tout, sinon 'ewen' ou 'christina'."""
    return {"facts": db.get_facts(active_only=not tous, limit=500, sujet=sujet)}


@app.patch("/api/facts/{fact_id}", dependencies=[Depends(auth.require_auth)])
async def modifier_fait(fact_id: int, payload: dict):
    if db.get_fact(fact_id) is None:
        raise HTTPException(status_code=404, detail="Fait introuvable")
    contenu = payload.get("content")
    actif = payload.get("active")
    # Toute intervention manuelle verrouille le fait : l'extraction
    # automatique ne doit plus revenir dessus.
    fait = db.update_fact(
        fact_id,
        content=contenu.strip() if isinstance(contenu, str) and contenu.strip() else None,
        active=bool(actif) if actif is not None else None,
        verrouille=True,
    )
    return {"fact": fait}


@app.delete("/api/facts/{fact_id}", dependencies=[Depends(auth.require_auth)])
async def oublier_fait(fact_id: int):
    """Desactive plutot que supprimer : le fait reste tracable dans l'archive."""
    if db.get_fact(fact_id) is None:
        raise HTTPException(status_code=404, detail="Fait introuvable")
    return {"fact": db.update_fact(fact_id, active=False, verrouille=True)}


# --------------------------------------------------------------------------
# Proactivite
# --------------------------------------------------------------------------

@app.get("/api/proactive/log", dependencies=[Depends(auth.require_auth)])
async def journal_proactif(limit: int = 50):
    autorise, raison = proactive.verifier_garde_fous()
    return {
        "entries": db.journal_proactif(limit),
        "autorise_maintenant": autorise,
        "raison": raison,
    }


@app.post("/api/proactive/run", dependencies=[Depends(auth.require_auth)])
async def declencher_tour(forcer: bool = False, envoyer: bool = False):
    """Declenche un tour de reflexion a la demande, pour regler le
    comportement sans attendre le prochain passage du scheduler.

    **Simulation par defaut.** La route rend la decision et le message qu'elle
    aurait envoye, sans rien ecrire ni notifier. Il faut `?envoyer=true` pour
    qu'elle parle vraiment.

    L'inverse a coute un message parasite dans la vraie conversation, poussé
    depuis un test : une route de diagnostic qui peut ecrire dans la
    conversation n'est pas un outil de diagnostic. En simulation, le journal
    des tours n'est pas alimente non plus — une decision jouee ne doit pas
    ressembler apres coup a une decision prise.

    - `forcer=true` : passe outre les garde-fous (plafond, conversation en
      cours, backoff). Le veilleur GPU, lui, n'est jamais consulte ici.
    - `envoyer=true` : envoie pour de vrai, notification comprise.
    """
    if not forcer:
        autorise, raison = proactive.verifier_garde_fous()
        if not autorise:
            return {"ecrire": False, "raison": raison, "garde_fous": "bloque"}

    async with hub.generation_lock:
        decision = await proactive.tour_de_reflexion()

    retenue = (
        proactive.motif_de_retenue(decision["message"], decision["declencheur"])
        if decision["ecrire"] else None
    )
    if not envoyer:
        return {**decision, "simulation": True, "envoye": False, "retenue": retenue}
    if retenue:
        return {**decision, "simulation": False, "envoye": False, "retenue": retenue}

    if decision["ecrire"]:
        await proactive.envoyer(
            decision["message"], decision["declencheur"], decision["raison"]
        )
    else:
        db.log_proactive(False, decision["declencheur"], decision["raison"])
    return {**decision, "simulation": False, "envoye": decision["ecrire"]}


# --------------------------------------------------------------------------
# Notifications push
# --------------------------------------------------------------------------

@app.get("/api/push/key", dependencies=[Depends(auth.require_auth)])
async def cle_push():
    return {"key": config.VAPID_PUBLIC_KEY, "configure": push.configure()}


@app.post("/api/push/subscribe", dependencies=[Depends(auth.require_auth)])
async def abonner_push(payload: dict):
    endpoint = payload.get("endpoint")
    cles = payload.get("keys") or {}
    if not endpoint or not cles.get("p256dh") or not cles.get("auth"):
        raise HTTPException(status_code=400, detail="Abonnement incomplet")
    # L'identifiant d'appareil est le meme que celui annonce a l'ouverture du
    # WebSocket : c'est lui qui permet de ne pas notifier un appareil qui a
    # deja la conversation sous les yeux.
    db.add_subscription(
        endpoint, cles["p256dh"], cles["auth"], payload.get("client_id")
    )
    log.info("appareil abonne aux notifications")
    return {"ok": True}


@app.post("/api/push/unsubscribe", dependencies=[Depends(auth.require_auth)])
async def desabonner_push(payload: dict):
    endpoint = payload.get("endpoint")
    if endpoint:
        db.delete_subscription(endpoint)
    return {"ok": True}


@app.post("/api/push/test", dependencies=[Depends(auth.require_auth)])
async def tester_push():
    n = await push.envoyer_a_tous(
        titre="Christina",
        corps="Notification de test. Si tu vois ca, tout marche.",
        forcer=True,
    )
    return {"envoyes": n, "abonnements": len(db.get_subscriptions())}


async def _extraire_en_fond(message_user: str, message_assistant: str, msg_id: int) -> None:
    """Extraction de faits hors du chemin de la requete : la conversation ne
    doit jamais attendre apres elle."""
    if not config.EXTRACTION_ACTIVE:
        return
    async with hub.generation_lock:
        try:
            await memory.extraire_faits(message_user, message_assistant, msg_id)
        except Exception:  # noqa: BLE001
            log.exception("extraction de faits echouee")


async def _generate(
    history_snapshot: list[dict], last_message_at, message_user: str = "",
    etat: dict | None = None,
) -> None:
    """Genere la reponse ; si la tache est annulee avant la livraison, la bulle
    provisoire est retiree de la base et des ecrans.

    Annuler, c'est ce qui arrive quand l'utilisateur envoie un nouveau message pendant
    qu'elle ecrit : la reponse en cours n'a pas vu ce message, elle est jetee et
    refaite avec lui."""
    etat = etat if etat is not None else {}
    etat.setdefault("msg_id", None)
    etat.setdefault("livre", False)
    try:
        await _generer(history_snapshot, last_message_at, message_user, etat)
    except asyncio.CancelledError:
        if etat["msg_id"] and not etat["livre"]:
            db.delete_message(etat["msg_id"])
            await hub.broadcast({"type": "annule", "id": etat["msg_id"]})
            log.info("reponse %s annulee : nouveau message de l'utilisateur", etat["msg_id"])
        raise


async def _generer(
    history_snapshot: list[dict], last_message_at, message_user: str, etat: dict
) -> None:
    """Genere la reponse et la diffuse a tous les appareils connectes."""
    async with hub.generation_lock:
        row = db.add_message(
            role="assistant",
            content="",
            persona_version=persona.version(),
            model=config.MODEL,
        )
        msg_id = row["id"]
        etat["msg_id"] = msg_id
        await hub.broadcast({"type": "generating", "id": msg_id})

        tentatives = 2 if config.POST_TRAITEMENT_TIC else 1
        content = ""
        try:
            # Le try couvre aussi la preparation. Place apres elle, une
            # exception ici laissait la bulle vide en base pour toujours, sans
            # le moindre message d'erreur : c'est ainsi qu'une constante
            # supprimee a fait taire Christina deux fois sans que rien ne se
            # voie, sinon une trace dans le journal.
            # Decide AVANT de generer : si une question finale est autorisee, le
            # flux passe tel quel. Sinon on retient la phrase en cours, pour
            # pouvoir la retirer sans qu'elle ait clignote a l'ecran.
            question_ok = (
                not config.POST_TRAITEMENT_QUESTIONS
                or style.question_autorisee(history_snapshot)
            )
            # On oriente la generation plutot que de tronquer apres coup : un
            # message qui n'est QU'une question ne peut pas etre elague sans
            # disparaitre, et trois questions d'affilee passaient malgre la regle.
            # Le post-traitement ne sert plus que de filet.
            consigne = None if question_ok else style.CONSIGNE_SANS_QUESTION
            usees = (
                style.expressions_usees(history_snapshot)
                if config.POST_TRAITEMENT_TIC else set()
            )
            if usees:
                log.info("expressions usees : %s", sorted(usees)[:12])
            clos = ()
            if config.POST_TRAITEMENT_TIC:
                # Un filet, pas une condition de la reponse : une erreur ici
                # ne doit jamais couter le message.
                try:
                    clos = suivi.sujets_clos(history_snapshot, message_user)
                except Exception:  # noqa: BLE001
                    log.exception("sujets clos introuvables")

            for tentative in range(tentatives):
                # Filtres neufs a chaque passe. Les phrases-gabarit ne sont
                # jamais affichees : une reponse qui n'etait faite que de ca n'a
                # rien montre a l'ecran, et peut etre refaite sans a-coup.
                filtres = []
                if config.POST_TRAITEMENT_TIC:
                    filtres.append(style.FiltreApprobations(message_user, usees, clos))
                if not question_ok:
                    filtres.append(style.FiltrePhraseEnCours())

                buffer = []
                async for chunk in llm.stream_reply(
                    history_snapshot, last_message_at, consigne_systeme=consigne
                ):
                    buffer.append(chunk)
                    visible = chunk
                    for f in filtres:
                        visible = f(visible)
                        if not visible:
                            break
                    if visible:
                        await hub.broadcast(
                            {"type": "delta", "id": msg_id, "chunk": visible}
                        )
                content = "".join(buffer).strip()
                if not (
                    config.POST_TRAITEMENT_TIC
                    and style.que_des_approbations(content, message_user, usees, clos)
                ):
                    break
                if tentative + 1 < tentatives:
                    log.info("reponse faite de gabarits seulement, regeneree : %r",
                             content[:120])
        except llm.OllamaError as exc:
            db.delete_message(msg_id)
            log.error("generation echouee : %s", exc)
            await hub.broadcast({"type": "error", "id": msg_id, "detail": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            db.delete_message(msg_id)
            log.exception("erreur inattendue pendant la generation")
            await hub.broadcast({"type": "error", "id": msg_id, "detail": str(exc)})
            return

        if not content:
            db.delete_message(msg_id)
            await hub.broadcast(
                {"type": "error", "id": msg_id, "detail": "Reponse vide du modele."}
            )
            return

        if config.POST_TRAITEMENT_TIC:
            # Ce qui entre dans le journal est ce qui servira d'exemple au
            # message suivant : c'est ici que la boucle se coupe.
            propre = style.retirer_approbations(content, message_user, usees, clos)
            if propre != content:
                log.info("phrases-gabarit retirees : %r -> %r", content[:120], propre[:120])
                content = propre

        if not question_ok:
            elague = style.retirer_question_finale(content)
            if elague != content:
                log.info("question finale retiree : %r", content[len(elague):].strip())
                content = elague

        db.set_content(msg_id, content)
        etat["livre"] = True
        await hub.broadcast(
            {
                "type": "done",
                "id": msg_id,
                "content": content,
                "created_at": row["created_at"],
                "persona_version": row["persona_version"],
                "model": row["model"],
            }
        )

    # Hors du verrou : la reponse est deja partie.

    # Notifier la reponse, pas seulement les messages spontanes : si l'utilisateur
    # ecrit puis ferme l'app, il doit savoir qu'elle a repondu. Le service
    # worker n'affichera rien sur un appareil ou l'app est au premier plan.
    tache_push = asyncio.create_task(
        push.envoyer_a_tous(titre="Christina", corps=content, msg_id=msg_id)
    )
    _tasks.add(tache_push)
    tache_push.add_done_callback(_tasks.discard)

    # L'extraction peut prendre son temps sans que la conversation attende.
    if message_user:
        tache = asyncio.create_task(_extraire_en_fond(message_user, content, msg_id))
        _tasks.add(tache)
        tache.add_done_callback(_tasks.discard)


async def _handle_user_message(data: dict) -> None:
    content = (data.get("content") or "").strip()
    media_id = data.get("media_id")
    if not content and not media_id:
        return

    client_msg_id = data.get("client_msg_id")
    if client_msg_id and db.find_by_client_msg_id(client_msg_id):
        # Renvoi apres reconnexion : deja enregistre, on ignore.
        log.info("doublon ignore (client_msg_id=%s)", client_msg_id)
        return

    # Si l'analyse du media n'est pas finie, on l'attend : sans description,
    # Christina n'aurait rien a commenter. Le temps de saisie de la legende
    # a deja rogne une partie de cette attente.
    if media_id:
        tache = _descriptions.get(media_id)
        if tache and not tache.done():
            await hub.broadcast({"type": "analyse", "media_id": media_id})
            try:
                await asyncio.wait_for(asyncio.shield(tache), timeout=600)
            except asyncio.TimeoutError:
                log.warning("analyse du media %s trop longue, on continue", media_id)

    # Capture AVANT d'inserer : l'ecart temporel se mesure par rapport au
    # message precedent, pas par rapport a celui qu'on vient de recevoir.
    last_message_at = db.last_message_at()

    try:
        reply_to = int(data["reply_to"]) if data.get("reply_to") else None
    except (TypeError, ValueError):
        reply_to = None

    row = db.add_message(
        role="user",
        content=content,
        client_id=data.get("client_id"),
        client_msg_id=client_msg_id,
        media_id=media_id,
        reply_to=reply_to,
    )
    if media_id:
        db.lier_media(media_id, row["id"])
    await hub.broadcast({"type": "message", "message": row})

    await _programmer_reponse(content or "[photo ou video]", last_message_at)


# --------------------------------------------------------------------------
# Plusieurs messages d'affilee
# --------------------------------------------------------------------------
# Avant, chaque message declenchait sa propre reponse, tout de suite. Deux
# messages envoyes a la suite donnaient une reponse glissee entre les deux —
# sa bulle etait creee avant le second — qui n'avait vu que le premier, puis
# une seconde reponse.
#
# Maintenant, comme quelqu'un qui lit par-dessus l'epaule :
# - elle attend un court instant apres chaque message, et tant que l'utilisateur tape ;
# - si un nouveau message arrive pendant qu'elle ecrit, la reponse en cours est
#   jetee et refaite avec tout ce qu'il a envoye ;
# - une reponse deja livree n'est jamais retiree.


class _Rafale:
    def __init__(self) -> None:
        self.tache: asyncio.Task | None = None
        self.etat: dict | None = None
        self.messages: list[str] = []
        self.ecart_depuis = None
        self.dernier_message = 0.0
        self.frappe_jusqua = 0.0


_rafale = _Rafale()


def _signaler_frappe() -> None:
    _rafale.frappe_jusqua = time.monotonic() + config.REPONSE_FRAPPE_S


async def _programmer_reponse(message_user: str, last_message_at) -> None:
    r = _rafale
    en_cours = r.tache is not None and not r.tache.done()
    livree = bool(r.etat and r.etat.get("livre"))

    if en_cours and not livree:
        r.tache.cancel()
        # Attendre la fin de l'annulation : la bulle provisoire doit avoir
        # disparu avant qu'une nouvelle soit creee.
        try:
            await r.tache
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    else:
        # Reponse precedente livree ou terminee : nouvelle rafale.
        r.messages = []

    if not r.messages:
        # L'ecart qui compte est celui d'avant le premier message de la rafale.
        r.ecart_depuis = last_message_at
    r.messages.append(message_user)
    r.dernier_message = time.monotonic()
    # Envoyer met fin a la frappe : sans ca, la derniere touche avant l'envoi
    # prolongeait l'attente de plusieurs secondes.
    r.frappe_jusqua = 0.0

    r.etat = {"msg_id": None, "livre": False}
    r.tache = asyncio.create_task(_repondre_apres_pause(r.etat))
    _tasks.add(r.tache)
    r.tache.add_done_callback(_tasks.discard)


async def _repondre_apres_pause(etat: dict) -> None:
    r = _rafale
    while True:
        maintenant = time.monotonic()
        reste = max(r.dernier_message + config.REPONSE_ATTENTE_S, r.frappe_jusqua) - maintenant
        if reste <= 0 or maintenant - r.dernier_message > config.REPONSE_ATTENTE_MAX_S:
            break
        await asyncio.sleep(min(reste, 0.5))

    history_snapshot = db.get_recent(config.CONTEXT_MESSAGES)
    await _generate(history_snapshot, r.ecart_depuis, "\n".join(r.messages), etat)


@app.websocket("/ws/voix")
async def websocket_voix(ws: WebSocket):
    """Appel vocal. Endpoint separe du chat : le trafic y est binaire et
    continu, et melanger les deux compliquerait les deux."""
    await voice_ws.gerer_appel(ws)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()

    # Premiere trame obligatoirement l'authentification. Le token ne passe pas
    # dans l'URL (les query strings finissent dans les logs).
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
        first = json.loads(raw)
    except (asyncio.TimeoutError, json.JSONDecodeError, WebSocketDisconnect):
        await ws.close(code=4401)
        return

    if first.get("type") != "auth" or not auth.verify(first.get("token")):
        try:
            await ws.send_json({"type": "error", "detail": "Token invalide."})
        finally:
            await ws.close(code=4401)
        return

    # `visible` est absent des clients d'avant cette version : les considerer
    # visibles est le comportement d'origine, et le pire cas est une
    # notification manquee, pas une notification de trop.
    await hub.add(ws, first.get("client_id"), bool(first.get("visible", True)))
    try:
        await ws.send_json(
            {
                "type": "ready",
                "max_id": db.max_id(),
                "persona_version": persona.version(),
                "model": config.MODEL,
                "clients": hub.count,
            }
        )

        while True:
            data = json.loads(await ws.receive_text())
            kind = data.get("type")

            if kind == "frappe":
                _signaler_frappe()
                continue

            if kind == "visibilite":
                await hub.set_visible(ws, bool(data.get("visible")))
                continue

            if kind == "sync":
                after_id = int(data.get("after_id") or 0)
                await ws.send_json(
                    {"type": "backlog", "messages": _fetch_since(after_id)}
                )

            elif kind == "user_message":
                await _handle_user_message(data)

            elif kind == "ping":
                await ws.send_json({"type": "pong"})

    except WebSocketDisconnect:
        pass
    except json.JSONDecodeError:
        log.warning("trame illisible, connexion fermee")
    except Exception:  # noqa: BLE001
        log.exception("erreur websocket")
    finally:
        await hub.remove(ws)


@app.exception_handler(404)
async def not_found(request, exc):
    return JSONResponse({"detail": "Introuvable"}, status_code=404)


def run() -> None:
    import uvicorn

    # log_config=None : uvicorn garde sa propre configuration par defaut, qui
    # ecrit sur la sortie standard uniquement. En la desactivant, ses journaux
    # remontent a la racine et suivent les notres jusqu'au fichier.
    uvicorn.run(
        app, host=config.HOST, port=config.PORT,
        log_level="info", log_config=None,
    )


if __name__ == "__main__":
    run()
