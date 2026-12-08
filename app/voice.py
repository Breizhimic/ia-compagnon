"""Moteur vocal : detection des tours de parole, transcription, synthese.

Chaine complete d'un tour d'appel :

    micro -> PCM 16 kHz -> VAD -> Whisper -> LLM -> Kokoro -> haut-parleur

Trois choix expliquent la forme de ce module.

**Le PCM brut plutot qu'un format compresse.** Le navigateur envoie du 16 kHz
mono en entiers 16 bits, exactement ce que Whisper attend : aucun decodage
serveur, aucune dependance a ffmpeg dans le chemin temps reel.

**Le decoupage par phrase.** La synthese ne demarre pas quand le LLM a fini,
mais des que sa premiere phrase est complete. C'est ce qui fait tenir le
budget d'environ une seconde : sans cela il faudrait attendre la reponse
entiere avant d'entendre le premier mot.

**Le VAD tourne sur le processeur.** Silero fait quelques centaines de
kilo-octets ; le laisser au GPU ne servirait qu'a le disputer au LLM.
"""

import logging
import re
import threading
import time

import numpy as np

from . import config, cuda_dll

log = logging.getLogger("compagnon.voix")

TAUX_MICRO = 16000        # ce que Whisper attend
TRAME_VAD = 512           # trame native de Silero a 16 kHz, soit 32 ms
TRAMES_PAR_BLOC = 8       # on analyse par blocs de 256 ms

_whisper = None
_kokoro = None
_verrou = threading.Lock()
# Date du dernier usage : les modeles vocaux sont liberes apres un temps mort
# (voir liberer()). Sans ca, un seul appel de trente secondes immobilisait leur
# VRAM jusqu'au prochain redemarrage du backend.
_dernier_usage = 0.0
# Passe a vrai des le premier chargement sur GPU et n'en redescend pas : le
# contexte CUDA survit a la liberation des modeles.
_contexte_cuda_ouvert = False

# Empreinte mesuree sur la 4080 : Whisper small en float16 et la session CUDA
# de Kokoro. Sert a estimer ce qui est a nous quand on cherche a savoir ce que
# les AUTRES applications consomment (voir gpu.pression_externe_mo).
VRAM_WHISPER_MO = 500
VRAM_KOKORO_MO = 530
# Le contexte CUDA du processus, lui, ne part pas avec les modeles : il reste
# jusqu'a l'arret du backend. Mesure a 187 Mo, negligeable devant le seuil.
VRAM_CONTEXTE_CUDA_MO = 190


# --------------------------------------------------------------------------
# Chargement des modeles
# --------------------------------------------------------------------------

def charger_whisper():
    """Charge Whisper une fois. GPU si possible, sinon processeur.

    Sur GPU la transcription est environ six fois plus rapide (0,3 s contre
    2,2 s pour quatre secondes d'audio), ce qui fait toute la difference pour
    la latence percue."""
    global _whisper, _contexte_cuda_ouvert
    if _whisper is not None:
        return _whisper

    with _verrou:
        if _whisper is not None:
            return _whisper

        cuda_dll.activer()
        from faster_whisper import WhisperModel

        for device, calcul in (("cuda", "int8_float16"), ("cpu", "int8")):
            try:
                t = time.time()
                modele = WhisperModel(
                    config.WHISPER_MODELE, device=device, compute_type=calcul
                )
                # Chauffe : le premier appel compile des noyaux et prendrait
                # deux secondes en pleine conversation.
                list(modele.transcribe(
                    np.zeros(TAUX_MICRO, dtype=np.float32), language="fr", beam_size=1
                )[0])
                log.info(
                    "whisper %s sur %s (%.1f s)",
                    config.WHISPER_MODELE, device, time.time() - t,
                )
                _whisper = modele
                if device == "cuda":
                    _contexte_cuda_ouvert = True
                return _whisper
            except Exception as exc:  # noqa: BLE001
                log.warning("whisper indisponible sur %s : %s", device, str(exc)[:160])

        raise RuntimeError("Aucun peripherique utilisable pour la transcription.")


def charger_kokoro():
    """Charge Kokoro, sur GPU si possible.

    Le gain est considerable et ne tient pas seulement a la vitesse : sur
    processeur la synthese oscillait entre 2 et 37 secondes selon la charge de
    la machine, sur GPU elle tient entre 0,43 et 0,66 s. C'est cette
    regularite qui rend la latence d'un appel previsible.

    `kokoro-onnx` ne demande jamais CUDA de lui-meme : il faut lui fournir sa
    session. D'ou `from_session`."""
    global _kokoro, _contexte_cuda_ouvert
    if _kokoro is not None:
        return _kokoro

    with _verrou:
        if _kokoro is not None:
            return _kokoro

        modele = config.KOKORO_MODELE
        voix = config.KOKORO_VOIX_FICHIER
        if not modele.exists() or not voix.exists():
            raise RuntimeError(
                f"Modeles Kokoro absents de {modele.parent}. Voir le README, "
                "section Appel vocal."
            )

        cuda_dll.activer()
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        t = time.time()
        session = None
        if config.KOKORO_GPU and "CUDAExecutionProvider" in ort.get_available_providers():
            try:
                session = ort.InferenceSession(
                    str(modele),
                    providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
                )
                if "CUDAExecutionProvider" not in session.get_providers():
                    log.warning("CUDA refuse par onnxruntime, repli sur le processeur")
                    session = None
            except Exception as exc:  # noqa: BLE001
                log.warning("session CUDA impossible (%s), repli processeur",
                            str(exc)[:120])
                session = None

        if session is None:
            session = ort.InferenceSession(
                str(modele), providers=["CPUExecutionProvider"]
            )

        if "CUDAExecutionProvider" in session.get_providers():
            _contexte_cuda_ouvert = True
        _kokoro = Kokoro.from_session(session, str(voix))
        # Chauffe : la premiere synthese est nettement plus lente.
        _kokoro.create(
            "Bonjour hello.", voice=config.KOKORO_VOIX,
            lang=config.KOKORO_LANGUE, speed=1.0,
        )
        log.info(
            "kokoro charge sur %s (%.1f s)",
            "GPU" if "CUDAExecutionProvider" in session.get_providers() else "processeur",
            time.time() - t,
        )
        return _kokoro


def vram_estimee_mo() -> int:
    """VRAM que nos modeles vocaux occupent en ce moment."""
    total = 0
    if _whisper is not None:
        total += VRAM_WHISPER_MO
    if _kokoro is not None:
        total += VRAM_KOKORO_MO
    if _contexte_cuda_ouvert:
        total += VRAM_CONTEXTE_CUDA_MO
    return total


def inactif_depuis_min() -> float | None:
    """Minutes ecoulees depuis le dernier usage vocal, None si rien n'est
    charge."""
    if _whisper is None and _kokoro is None:
        return None
    if _dernier_usage == 0.0:
        return None
    return (time.monotonic() - _dernier_usage) / 60


def liberer() -> int:
    """Decharge Whisper et Kokoro. Retourne la VRAM rendue, en Mo.

    Les deux tiennent environ 1,3 Go a eux deux. C'est peu face au modele de
    langue, mais c'etait immobilise en permanence des le premier appel, alors
    qu'un appel dure quelques minutes par jour. Le rechargement coute quelques
    secondes, payees au decrochage suivant — un moment ou l'on attend deja."""
    global _whisper, _kokoro
    with _verrou:
        rendu = vram_estimee_mo()
        if not rendu:
            return 0
        _whisper = None
        _kokoro = None

    # CTranslate2 comme onnxruntime liberent leur memoire quand l'objet est
    # collecte : le ramassage explicite n'est pas cosmetique ici.
    import gc
    gc.collect()
    rendu -= VRAM_CONTEXTE_CUDA_MO if _contexte_cuda_ouvert else 0
    log.info("modeles vocaux liberes (environ %d Mo rendus)", rendu)
    return max(0, rendu)


def charger_vad():
    from faster_whisper.vad import get_vad_model

    return get_vad_model()


# --------------------------------------------------------------------------
# Detection des tours de parole
# --------------------------------------------------------------------------

class DetecteurDeTours:
    """Decide quand l'utilisateur a fini de parler.

    Silero reinitialise son etat interne a chaque appel : il n'est pas prevu
    pour du streaming continu. On l'applique donc par blocs de 256 ms, ce qui
    reste tres peu couteux sur processeur et suffit largement a reperer une
    fin de phrase.
    """

    def __init__(self) -> None:
        self._vad = charger_vad()
        self._reste = np.zeros(0, dtype=np.float32)
        self.audio = np.zeros(0, dtype=np.float32)
        self.parle = False
        self._silence_ms = 0.0
        self._parole_ms = 0.0

    def reinitialiser(self) -> None:
        self._reste = np.zeros(0, dtype=np.float32)
        self.audio = np.zeros(0, dtype=np.float32)
        self.parle = False
        self._silence_ms = 0.0
        self._parole_ms = 0.0

    def ajouter(self, echantillons: np.ndarray) -> dict:
        """Retourne l'etat du tour : debut de parole, fin de tour, ou rien."""
        self._reste = np.concatenate([self._reste, echantillons])
        evenement = {"debut": False, "fin": False}

        taille_bloc = TRAME_VAD * TRAMES_PAR_BLOC
        while len(self._reste) >= taille_bloc:
            bloc, self._reste = self._reste[:taille_bloc], self._reste[taille_bloc:]

            try:
                probas = np.asarray(self._vad(bloc)).ravel()
            except Exception:  # noqa: BLE001
                # En cas de pepin du VAD, on considere le bloc comme de la
                # parole : mieux vaut transcrire pour rien que rater un tour.
                probas = np.ones(TRAMES_PAR_BLOC, dtype=np.float32)

            ms_par_trame = 1000 * TRAME_VAD / TAUX_MICRO
            for p in probas:
                if p >= config.VAD_SEUIL:
                    if not self.parle and self._parole_ms == 0:
                        evenement["debut"] = True
                    self._parole_ms += ms_par_trame
                    self._silence_ms = 0.0
                    if self._parole_ms >= config.VAD_PAROLE_MIN_MS:
                        self.parle = True
                else:
                    self._silence_ms += ms_par_trame

            # On ne conserve l'audio qu'a partir du moment ou l'on a commence
            # a parler, pour ne pas transcrire des minutes de silence.
            if self.parle or self._parole_ms > 0:
                self.audio = np.concatenate([self.audio, bloc])

            duree_s = len(self.audio) / TAUX_MICRO
            trop_long = duree_s >= config.VAD_TOUR_MAX_S
            fin_de_silence = (
                self.parle and self._silence_ms >= config.VAD_SILENCE_FIN_MS
            )
            if fin_de_silence or (trop_long and self.parle):
                evenement["fin"] = True
                break

        return evenement

    def extraire(self) -> np.ndarray:
        """Recupere le tour capture et repart a zero."""
        audio = self.audio
        self.reinitialiser()
        return audio


# --------------------------------------------------------------------------
# Transcription et synthese
# --------------------------------------------------------------------------

def pcm16_vers_float(donnees: bytes) -> np.ndarray:
    return np.frombuffer(donnees, dtype=np.int16).astype(np.float32) / 32768.0


def float_vers_pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()


def transcrire(audio: np.ndarray) -> str:
    global _dernier_usage
    modele = charger_whisper()
    _dernier_usage = time.monotonic()
    segments, _ = modele.transcribe(
        audio,
        language="fr",
        beam_size=1,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    return " ".join(s.text for s in segments).strip()


# Mots-outils tres frequents et peu ambigus entre les deux langues.
_MOTS_FR = {
    "je", "tu", "il", "elle", "on", "nous", "vous", "ils", "le", "la", "les",
    "un", "une", "des", "du", "de", "et", "est", "sont", "pas", "que", "qui",
    "pour", "avec", "dans", "sur", "mais", "ton", "ta", "tes", "mon", "ma",
    "ca", "ça", "cest", "jai", "tas", "bien", "tout", "plus", "moi", "toi",
}
_MOTS_EN = {
    "the", "you", "your", "i", "is", "are", "was", "it", "that", "this",
    "and", "but", "not", "with", "for", "have", "has", "do", "does", "did",
    "what", "how", "why", "just", "really", "yeah", "im", "its", "dont",
    "thats", "about", "like", "know", "think", "good", "well",
}


def semble_francais(texte: str) -> bool:
    """Filet de securite : la reponse est-elle en francais ?

    La consigne demande a Christina de repondre en anglais pendant un appel,
    mais elle y revient parfois — sa persona et tout l'historique sont en
    francais. Lu avec des regles de prononciation anglaises, le francais donne
    un accent inecoutable. Mieux vaut alors traduire avant de parler.

    Comptage de mots-outils plutot qu'une bibliotheque : sur des phrases de
    messagerie, c'est fiable et instantane."""
    mots = re.findall(r"[a-zA-Zàâçéèêëîïôûùüÿœ']+", texte.lower())
    mots = [m.replace("'", "") for m in mots]
    if len(mots) < 3:
        # Trop court pour trancher : les accents restent un indice.
        return bool(re.search(r"[àâçéèêëîïôûùü]", texte))
    fr = sum(1 for m in mots if m in _MOTS_FR)
    en = sum(1 for m in mots if m in _MOTS_EN)
    if fr == en == 0:
        return bool(re.search(r"[àâçéèêëîïôûùü]", texte))
    return fr > en


def rogner_silence(audio: np.ndarray, taux: int,
                   seuil: float = 0.01) -> np.ndarray:
    """Retire le silence que Kokoro ajoute autour de chaque synthese.

    Mesure : 30 a 40 ms en tete, 70 a 160 ms en queue. Sur une reponse de
    trois phrases synthetisees separement, cela fait pres de 0,4 s de blanc
    au milieu de la parole — c'est une cause directe de l'effet sacade,
    independante de la qualite de la voix.

    On ne rogne pas a ras : une petite marge preserve les attaques de
    consonnes et laisse une respiration entre les phrases."""
    fort = np.abs(audio) > seuil
    if not fort.any():
        return audio

    premier = int(np.argmax(fort))
    dernier = len(fort) - int(np.argmax(fort[::-1]))
    marge_tete = int(taux * config.TTS_MARGE_TETE_MS / 1000)
    marge_queue = int(taux * config.TTS_MARGE_QUEUE_MS / 1000)
    return audio[max(0, premier - marge_tete):min(len(audio), dernier + marge_queue)]


def synthetiser(texte: str, rogner: bool = True) -> tuple[np.ndarray, int]:
    global _dernier_usage
    kokoro = charger_kokoro()
    _dernier_usage = time.monotonic()
    echantillons, taux = kokoro.create(
        texte,
        voice=config.KOKORO_VOIX,
        lang=config.KOKORO_LANGUE,
        speed=config.KOKORO_VITESSE,
    )
    audio = np.asarray(echantillons, dtype=np.float32)
    if rogner:
        audio = rogner_silence(audio, taux)
    return audio, taux


# --------------------------------------------------------------------------
# Decoupage pour la synthese incrementale
# --------------------------------------------------------------------------

_FIN_PHRASE = re.compile(r"[.!?…]+[\s\n]|[.!?…]+$")
# Virgule, point-virgule, deux-points : des respirations acceptables pour
# couper le TOUT premier morceau, quand chaque dixieme de seconde compte.
_COUPURE_DOUCE = re.compile(r"[,;:][\s\n]")


class DecoupeurDePhrases:
    """Rend des groupes de phrases au fil de la generation du LLM.

    **Les morceaux sont volontairement gros.** Mesure a l'appui, Kokoro a un
    cout fixe d'environ deux secondes par appel et un cout marginal presque
    nul : synthetiser « Ah ouais, » prend aussi longtemps qu'une reponse
    entiere. Decouper fin ne fait donc rien gagner, et provoque des blancs des
    qu'un morceau dure moins longtemps que la synthese du suivant — c'est la
    cause principale d'une voix hachee.

    Avec une persona qui vise des reponses courtes, la plupart des reponses
    passent ainsi en une seule synthese, sans aucune coupure.
    """

    def __init__(self, minimum: int = 200, premier_minimum: int = 0) -> None:
        self._tampon = ""
        self._minimum = minimum
        self._premier_minimum = premier_minimum or minimum
        self._premier = True

    def _chercher(self, depuis: int, minimum: int, douce: bool):
        candidats = [_FIN_PHRASE.search(self._tampon, depuis)]
        if douce:
            candidats.append(_COUPURE_DOUCE.search(self._tampon, depuis))
        trouves = [m for m in candidats if m]
        return min(trouves, key=lambda m: m.end()) if trouves else None

    def ajouter(self, morceau: str) -> list[str]:
        self._tampon += morceau
        pretes = []
        while True:
            minimum = self._premier_minimum if self._premier else self._minimum
            depart, coupe = 0, None
            while True:
                m = self._chercher(depart, minimum, douce=self._premier)
                if not m:
                    break
                if m.end() >= minimum:
                    coupe = m.end()
                    break
                depart = m.end()

            if coupe is None:
                break
            pretes.append(self._tampon[:coupe].strip())
            self._tampon = self._tampon[coupe:]
            self._premier = False
        return pretes

    def fin(self) -> str:
        reste, self._tampon = self._tampon.strip(), ""
        return reste
