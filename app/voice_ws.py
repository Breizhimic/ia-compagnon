"""Session d'appel vocal sur WebSocket.

Protocole. Le client envoie des trames binaires de PCM 16 bits mono a 16 kHz,
et de rares messages JSON de controle. Le serveur repond par des evenements
JSON et par des trames binaires de PCM 16 bits a la frequence de Kokoro. La
distinction est sans ambiguite : binaire montant = micro, binaire descendant =
voix de Christina.

Deroulement d'un tour :

    micro -> VAD -> Whisper -> journal -> LLM -> phrases -> Kokoro -> client

Deux points meritent l'attention.

**La reception ne s'arrete jamais.** Meme pendant que Christina parle, les
trames du micro continuent d'etre analysees : c'est ce qui permet de lui
couper la parole. La generation tourne donc dans une tache separee, qu'on
annule si l'utilisateur reprend la parole.

**Les echanges rejoignent le journal commun.** Un appel n'est pas une
conversation a part : ce qui s'y dit est enregistre comme des messages, diffuse
aux clients texte connectes, et donne lieu a la meme extraction de faits. Elle
se souvient d'un appel comme d'une conversation ecrite.

**Elle parle anglais, le journal reste francais.** La voix de synthese sonne
naturelle en anglais et affublee d'un accent penible en francais. Christina
repond donc en anglais pendant les appels, et une traduction francaise est
produite apres coup pour le fil de conversation. L'utilisateur l'entend sans delai, le
texte francais le rejoint quelques secondes plus tard. Le reste du systeme —
chat ecrit, transcription de ce qu'il dit, memoire — demeure integralement en
francais.
"""

import asyncio
import json
import logging
import time

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from . import auth, config, db, llm, memory, persona, style, voice
from .hub import hub

log = logging.getLogger("compagnon.appel")

# Sa persona est ecrite pour la messagerie : « mdrr », les points de suspension,
# les abreviations. Prononces par une synthese vocale, ces marqueurs sonnent
# faux ou ne se disent tout simplement pas. On le lui rappelle a chaque tour
# d'appel.
# Va dans le prompt SYSTEME, jamais en dernier message utilisateur : place la,
# le modele repondait a la consigne au lieu de repondre a l'utilisateur et servait
# « je vais bien merci » quoi qu'on lui dise.
#
# Redigee EN ANGLAIS a dessein. Une consigne francaise noyee dans une persona
# de huit mille caracteres en francais, suivie d'un historique francais, ne
# pesait pas assez : elle continuait de repondre en francais, que la synthese
# lisait avec des regles anglaises — d'ou un accent inecoutable. La langue de
# la consigne est en elle-meme un signal.
CONSIGNE_ORAL = """## PHONE CALL — LANGUAGE OVERRIDE

You are on a phone call right now. He hears you, he does not read you.

**Write your reply in ENGLISH. Only English. Every single word.**

This overrides the French-spelling section of your persona, which applies to
written chat only. Your synthetic voice sounds natural in English and has a
painful accent in French, so French is not an option here.

He speaks to you in French and understands your English perfectly. That is
normal. Never mention it, never apologise for it, never switch back to French,
never translate yourself.

You are exactly the same person as in writing: same bluntness, same tastes,
same reactions, same short replies. Only the language changes.

Write only words that can be spoken aloud: no abbreviations, no acronyms, no
emoji. A laugh is written "haha".

**Punctuate firmly.** Punctuation is what gives your voice its intonation: a
question without a question mark is read flat, and surprise without an
exclamation mark falls flat. Always end questions with "?" and mark
exclamations with "!". Commas create the breathing pauses. Avoid ellipses,
they produce odd silences.

Answer what he just said. No stock politeness formulas."""


class SessionVocale:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.detecteur: voice.DetecteurDeTours | None = None
        self.tache: asyncio.Task | None = None
        # (id du message, ce qu'elle a dit en anglais, ce que l'utilisateur avait dit).
        # Traite apres l'appel : voir finaliser_tout.
        self._a_traduire: list[tuple[int, str, str]] = []
        self.parle = False          # Christina est en train de parler
        self.taux_sortie = 24000

    # ----------------------------------------------------------------- envoi
    async def evenement(self, **charge) -> None:
        try:
            await self.ws.send_json(charge)
        except Exception:  # noqa: BLE001
            pass

    async def audio(self, echantillons: np.ndarray) -> None:
        try:
            await self.ws.send_bytes(voice.float_vers_pcm16(echantillons))
        except Exception:  # noqa: BLE001
            pass

    async def prononcer(self, phrase: str) -> bool:
        """Synthetise et envoie. Retourne True si le texte etait en francais.

        La consigne demande a Christina de repondre en anglais pendant un
        appel, mais sa persona et tout l'historique sont en francais et elle y
        revient parfois. Lu avec des regles anglaises, le francais donne un
        accent inecoutable : on traduit alors avant de parler. Un demi-seconde,
        contre une reponse incomprehensible."""
        francais = voice.semble_francais(phrase)
        a_dire = phrase
        if francais:
            log.info("reponse en francais malgre la consigne, traduction avant synthese")
            try:
                traduit = await llm.traduire_en_anglais(phrase)
                if traduit:
                    a_dire = traduit
            except Exception:  # noqa: BLE001
                log.warning("traduction vers l'anglais impossible, on dit tel quel")

        echantillons, taux = await asyncio.to_thread(voice.synthetiser, a_dire)
        self.taux_sortie = taux
        await self.audio(echantillons)
        return francais

    # ------------------------------------------------------ apres l'appel
    async def finaliser_tout(self) -> None:
        """Traduit le journal et nourrit la memoire, une fois l'appel fini.

        Traduire apres chaque tour semblait astucieux, mais les requetes
        s'empilaient chez Ollama : mesure a l'appui, le premier token du tour
        suivant passait de 1,6 s a 7,7 s au fil de la conversation. Tout est
        donc repousse a la fin de l'appel, ou plus rien n'attend.

        Le fil affiche l'anglais pendant l'appel, puis bascule en francais
        quelques secondes apres avoir raccroche."""
        if not self._a_traduire:
            return

        log.info("apres l'appel : %d message(s) a finaliser", len(self._a_traduire))
        for msg_id, anglais, message_ewen in self._a_traduire:
            # Chaine vide : le tour etait deja en francais au journal, il ne
            # reste que la memoire a nourrir.
            if not anglais:
                lignes = db.get_after(msg_id - 1, limit=1)
                francais = lignes[0]["content"] if lignes else ""
                if config.EXTRACTION_ACTIVE and message_ewen and francais:
                    try:
                        await memory.extraire_faits(message_ewen, francais, msg_id)
                    except Exception:  # noqa: BLE001
                        log.exception("extraction de faits impossible")
                continue

            francais = anglais
            try:
                traduit = await llm.traduire_en_francais(anglais)
                if traduit:
                    francais = traduit
                    db.set_content(msg_id, francais)
                    # Rediffuser un "done" suffit : les clients remplacent le
                    # texte de la bulle par son id.
                    await hub.broadcast(
                        {"type": "done", "id": msg_id, "content": francais}
                    )
                    log.info("traduit : %s", francais[:70])
            except Exception:  # noqa: BLE001
                log.warning("traduction impossible, l'anglais reste au journal")

            if config.EXTRACTION_ACTIVE and message_ewen:
                try:
                    await memory.extraire_faits(message_ewen, francais, msg_id)
                except Exception:  # noqa: BLE001
                    log.exception("extraction de faits impossible")

        self._a_traduire.clear()

    # ---------------------------------------------------------- decrochage
    async def decrocher(self) -> None:
        """C'est elle qui parle en premier.

        Quand on appelle quelqu'un, c'est lui qui decroche et qui dit quelque
        chose ; attendre en silence que l'appelant se lance est artificiel.
        L'ouverture est generee plutot que figee, pour qu'elle tienne compte
        du temps ecoule depuis le dernier echange : apres trois jours de
        silence, un simple "allo" n'est pas la bonne entree en matiere."""
        historique = db.get_recent(config.CONTEXT_MESSAGES)
        avant = db.last_message_at()
        consigne = (
            "[Il vient de t'appeler et tu decroches. Dis les quelques mots par "
            "lesquels tu decroches, tres court, comme au telephone. Rien "
            "d'autre.]"
        )

        ligne = db.add_message(
            role="assistant", content="",
            persona_version=persona.version(), model=config.MODEL,
        )
        await self.evenement(type="reponse_debut", id=ligne["id"])
        await hub.broadcast({"type": "generating", "id": ligne["id"]})

        morceaux: list[str] = []
        self.parle = True
        try:
            async for fragment in llm.stream_reply(
                historique, avant, consigne, consigne_systeme=CONSIGNE_ORAL
            ):
                morceaux.append(fragment)
                await hub.broadcast(
                    {"type": "delta", "id": ligne["id"], "chunk": fragment}
                )
            texte = "".join(morceaux).strip()
            if texte:
                echantillons, taux = await asyncio.to_thread(voice.synthetiser, texte)
                self.taux_sortie = taux
                await self.audio(echantillons)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("echec du decrochage")
        finally:
            self.parle = False
            texte = "".join(morceaux).strip()
            if texte:
                db.set_content(ligne["id"], texte)
                await hub.broadcast({
                    "type": "done", "id": ligne["id"], "content": texte,
                    "created_at": ligne["created_at"],
                    "persona_version": ligne["persona_version"],
                    "model": ligne["model"],
                })
                log.info("decrochage : %s", texte[:80])
                # Sans extraction : un « allo » n'apprend rien sur l'utilisateur.
                self._a_traduire.append((ligne["id"], texte, ""))
            else:
                db.delete_message(ligne["id"])
            await self.evenement(type="reponse_fin", id=ligne["id"])

    # ------------------------------------------------------------- un tour
    async def traiter_tour(self, capture: np.ndarray) -> None:
        """Transcrit, fait repondre Christina, et renvoie sa voix."""
        depart = time.perf_counter()
        duree = len(capture) / voice.TAUX_MICRO
        texte = await asyncio.to_thread(voice.transcrire, capture)
        t_stt = time.perf_counter() - depart
        if not texte.strip():
            log.info("tour de %.1f s sans parole exploitable", duree)
            await self.evenement(type="tour_vide")
            return

        log.info("transcrit (%.1f s) : %s", duree, texte[:80])

        # Le tour rejoint le journal commun, comme un message ecrit.
        avant = db.last_message_at()
        ligne = db.add_message(role="user", content=texte, client_id="appel")
        await self.evenement(type="transcription", id=ligne["id"], texte=texte)
        await hub.broadcast({"type": "message", "message": ligne})

        historique = db.get_recent(config.CONTEXT_MESSAGES)
        question_ok = (
            not config.POST_TRAITEMENT_QUESTIONS
            or style.question_autorisee(historique)
        )
        # Comme a l'ecrit : on oriente la generation, le post-traitement ne
        # sert que de filet.
        consigne_sys = CONSIGNE_ORAL
        if not question_ok:
            consigne_sys = CONSIGNE_ORAL + "\n\n" + style.CONSIGNE_SANS_QUESTION

        reponse = db.add_message(
            role="assistant", content="",
            persona_version=persona.version(), model=config.MODEL,
        )
        await self.evenement(type="reponse_debut", id=reponse["id"])
        await hub.broadcast({"type": "generating", "id": reponse["id"]})

        # Gros morceaux : voir DecoupeurDePhrases. Couper fin ne gagne rien et
        # hache la voix.
        decoupeur = voice.DecoupeurDePhrases()
        morceaux: list[str] = []   # fragments bruts du LLM
        dits: list[str] = []       # ce qui a reellement ete prononce
        self.parle = True

        premier_son = [None]
        etait_francais = [False]

        async def dire(phrase: str) -> None:
            t = time.perf_counter()
            if await self.prononcer(phrase):
                etait_francais[0] = True
            if premier_son[0] is None:
                premier_son[0] = time.perf_counter() - depart
                log.info(
                    "latence : transcription %.2f s | 1re phrase du LLM %.2f s | "
                    "synthese %.2f s | TOTAL %.2f s",
                    t_stt, t_llm[0] - t_stt, time.perf_counter() - t, premier_son[0],
                )

        t_llm = [0.0]
        try:
            async for fragment in llm.stream_reply(
                historique, avant, consigne_systeme=consigne_sys
            ):
                morceaux.append(fragment)
                if t_llm[0] == 0.0:
                    t_llm[0] = time.perf_counter() - depart
                await hub.broadcast(
                    {"type": "delta", "id": reponse["id"], "chunk": fragment}
                )
                for phrase in decoupeur.ajouter(fragment):
                    dits.append(phrase)
                    await dire(phrase)

            # Le retrait de la question finale ne s'applique qu'a ce qui n'a
            # pas encore ete prononce : on ne peut pas reprendre un son deja
            # parti. Avec de gros morceaux, ce reste est souvent la reponse
            # entiere — d'ou la precaution de ne pas la vider completement.
            reste = decoupeur.fin()
            if reste and not question_ok:
                seule_question = (
                    style.finit_par_question(reste)
                    and len(style.decouper_phrases(reste)) < 2
                )
                if dits and seule_question:
                    log.info("question finale retiree de l'appel")
                    reste = ""
                else:
                    elague = style.retirer_question_finale(reste)
                    if elague != reste:
                        log.info("question finale retiree de l'appel")
                    reste = elague

            if reste:
                dits.append(reste)
                await dire(reste)

            complet = " ".join(d for d in dits if d).strip()

        except asyncio.CancelledError:
            # L'utilisateur a repris la parole : on garde ce qui a ete dit.
            complet = "".join(morceaux).strip()
            log.info("generation interrompue par l'utilisateur")
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("echec pendant le tour vocal")
            await self.evenement(type="erreur", detail=str(exc)[:200])
            complet = "".join(morceaux).strip()
        finally:
            self.parle = False
            if complet:
                db.set_content(reponse["id"], complet)
                await hub.broadcast({
                    "type": "done", "id": reponse["id"], "content": complet,
                    "created_at": reponse["created_at"],
                    "persona_version": reponse["persona_version"],
                    "model": reponse["model"],
                })
                if etait_francais[0]:
                    # Deja en francais dans le journal : rien a traduire, on
                    # se contente de nourrir la memoire apres l'appel.
                    self._a_traduire.append((reponse["id"], "", texte))
                else:
                    self._a_traduire.append((reponse["id"], complet, texte))
            else:
                db.delete_message(reponse["id"])
            await self.evenement(type="reponse_fin", id=reponse["id"])

    # -------------------------------------------------------------- boucle
    async def annuler_generation(self) -> None:
        if self.tache and not self.tache.done():
            self.tache.cancel()
            try:
                await self.tache
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.tache = None

    async def recevoir_audio(self, donnees: bytes) -> None:
        assert self.detecteur is not None
        etat = self.detecteur.ajouter(voice.pcm16_vers_float(donnees))

        if etat["debut"]:
            await self.evenement(type="parole_debut")
            # Couper la parole : si Christina parlait, on s'arrete net.
            if self.parle:
                await self.annuler_generation()
                await self.evenement(type="interruption")

        if etat["fin"]:
            capture = self.detecteur.extraire()
            await self.evenement(type="parole_fin")
            await self.annuler_generation()
            self.tache = asyncio.create_task(self.traiter_tour(capture))


async def gerer_appel(ws: WebSocket) -> None:
    await ws.accept()

    try:
        premiere = json.loads(
            await asyncio.wait_for(ws.receive_text(), timeout=10.0)
        )
    except Exception:  # noqa: BLE001
        await ws.close(code=4401)
        return

    if premiere.get("type") != "auth" or not auth.verify(premiere.get("token")):
        await ws.close(code=4401)
        return

    if not config.VOIX_ACTIVE:
        await ws.send_json({"type": "erreur", "detail": "Appel vocal desactive."})
        await ws.close()
        return

    session = SessionVocale(ws)

    # Le tout premier appel aux modeles coute une dizaine de secondes. On le
    # paie ici, pendant que l'utilisateur voit "connexion", plutot qu'au
    # milieu de sa premiere phrase.
    await session.evenement(type="chargement")
    try:
        await asyncio.to_thread(voice.charger_whisper)
        await asyncio.to_thread(voice.charger_kokoro)
        session.detecteur = await asyncio.to_thread(voice.DetecteurDeTours)
    except Exception as exc:  # noqa: BLE001
        log.exception("chargement des modeles vocaux impossible")
        await session.evenement(type="erreur", detail=str(exc)[:300])
        await ws.close()
        return

    await session.evenement(
        type="pret", taux_micro=voice.TAUX_MICRO, taux_sortie=24000
    )
    log.info("appel demarre")

    # Elle decroche et parle la premiere.
    session.tache = asyncio.create_task(session.decrocher())

    try:
        while True:
            message = await ws.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if (donnees := message.get("bytes")) is not None:
                await session.recevoir_audio(donnees)
            elif (texte := message.get("text")) is not None:
                controle = json.loads(texte)
                if controle.get("type") == "raccrocher":
                    break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("erreur pendant l'appel")
    finally:
        await session.annuler_generation()
        log.info("appel termine")
        try:
            await session.finaliser_tout()
        except Exception:  # noqa: BLE001
            log.exception("finalisation de l'appel impossible")

