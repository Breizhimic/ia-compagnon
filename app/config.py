"""Configuration lue depuis .env (voir .env.example)."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("MODEL", "gemma3:12b")
NUM_CTX = int(os.environ.get("NUM_CTX", "8192"))
KEEP_ALIVE = os.environ.get("KEEP_ALIVE", "30m")
# Les modeles hybrides (Qwen3 et suivants) emettent un bloc <think> avant leur
# reponse. Dans une messagerie, ca s'afficherait dans la bulle.
DESACTIVER_THINKING = os.environ.get("DESACTIVER_THINKING", "1") == "1"

AUTH_TOKEN = os.environ.get("AUTH_TOKEN", "").strip()

DB_PATH = ROOT / os.environ.get("DB_PATH", "data/compagnon.db")
PERSONA_DIR = ROOT / "persona"
PERSONA_VERSION = os.environ.get("PERSONA_VERSION", "").strip()
WEB_DIR = ROOT / "web"

CONTEXT_MESSAGES = int(os.environ.get("CONTEXT_MESSAGES", "40"))

# --- Vision ---
# Modele separe : le modele conversationnel est texte seul depuis le passage
# au 14B. Il n'est sollicite qu'une fois par media, a l'envoi.
MODEL_VISION = os.environ.get("MODEL_VISION", "qwen2.5vl:7b")
MEDIA_DIR = ROOT / os.environ.get("MEDIA_DIR", "data/medias")
MEDIA_MAX_MO = int(os.environ.get("MEDIA_MAX_MO", "40"))
# Nombre d'images extraites d'une video pour la decrire.
VIDEO_FRAMES = int(os.environ.get("VIDEO_FRAMES", "6"))
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
TIMEZONE = os.environ.get("TIMEZONE", "Europe/Paris")

# Journal sur disque. Indispensable quand le backend est lance par le
# Planificateur de taches : il n'a alors aucune console ou ecrire.
_log = os.environ.get("LOG_FICHIER", "data/backend.log").strip()
LOG_FICHIER = (ROOT / _log) if _log else None

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8393"))

# --- Voix (phase 5) ---
VOIX_ACTIVE = os.environ.get("VOIX_ACTIVE", "1") == "1"
# small : bon compromis. medium serait plus juste mais double la latence.
WHISPER_MODELE = os.environ.get("WHISPER_MODELE", "small")
MODELS_DIR = ROOT / os.environ.get("MODELS_DIR", "models")
KOKORO_MODELE = MODELS_DIR / "kokoro-v1.0.onnx"
KOKORO_VOIX_FICHIER = MODELS_DIR / "voices-v1.0.bin"
KOKORO_VOIX = os.environ.get("KOKORO_VOIX", "ff_siwis")
# Phonemisation. "fr-fr" prononce a la francaise ; une voix anglaise avec
# "fr-fr" garde son accent mais sonne souvent plus naturelle que la seule
# voix francaise disponible.
KOKORO_LANGUE = os.environ.get("KOKORO_LANGUE", "fr-fr")
KOKORO_VITESSE = float(os.environ.get("KOKORO_VITESSE", "1.0"))
# Synthese sur GPU : dix fois plus rapide et surtout reguliere. Suppose
# onnxruntime-gpu, et un cache KV quantifie cote Ollama pour laisser la place
# (voir README, section Appel vocal). Mettre a 0 pour revenir au processeur.
KOKORO_GPU = os.environ.get("KOKORO_GPU", "1") == "1"
# Marges conservees autour de chaque synthese apres rognage du silence.
TTS_MARGE_TETE_MS = int(os.environ.get("TTS_MARGE_TETE_MS", "15"))
TTS_MARGE_QUEUE_MS = int(os.environ.get("TTS_MARGE_QUEUE_MS", "60"))

# Detection des tours de parole
VAD_SEUIL = float(os.environ.get("VAD_SEUIL", "0.5"))
# Silence qui marque la fin d'un tour. Trop court, elle coupe la parole ;
# trop long, la conversation traine.
VAD_SILENCE_FIN_MS = int(os.environ.get("VAD_SILENCE_FIN_MS", "550"))
# En dessous, on considere que c'etait un bruit, pas une prise de parole.
VAD_PAROLE_MIN_MS = int(os.environ.get("VAD_PAROLE_MIN_MS", "250"))
VAD_TOUR_MAX_S = float(os.environ.get("VAD_TOUR_MAX_S", "30"))

# --- Style ---
# Retire la question finale quand l'une des deux dernieres reponses en
# contenait deja une. La persona demande au plus un message sur trois ; quatre
# versions n'ont pas suffi a le tenir, on l'applique donc apres coup.
POST_TRAITEMENT_QUESTIONS = os.environ.get("POST_TRAITEMENT_QUESTIONS", "1") == "1"
# Le tic « X, c'est bien » se propage par l'historique : le modele imite ses
# propres messages precedents. Une regle de persona ne peut pas gagner contre
# quarante messages d'exemple contraire, il faut couper la boucle.
POST_TRAITEMENT_TIC = os.environ.get("POST_TRAITEMENT_TIC", "1") == "1"

# --- Messages d'affilee ---
# Attente apres un message de l'utilisateur avant de repondre, pour qu'un second message
# envoye juste apres soit lu avec le premier.
REPONSE_ATTENTE_S = float(os.environ.get("REPONSE_ATTENTE_S", "2.5"))
# Tant qu'il tape, elle attend : chaque signal de frappe prolonge de tant.
REPONSE_FRAPPE_S = float(os.environ.get("REPONSE_FRAPPE_S", "3.5"))
# Au-dela, elle repond meme s'il tape encore.
REPONSE_ATTENTE_MAX_S = float(os.environ.get("REPONSE_ATTENTE_MAX_S", "60"))

# --- Memoire ---
EXTRACTION_ACTIVE = os.environ.get("EXTRACTION_ACTIVE", "1") == "1"

# --- Proactivite ---
PROACTIF_ACTIF = os.environ.get("PROACTIF_ACTIF", "1") == "1"
# Intervalle du tour de reflexion. Ce n'est pas la frequence des messages :
# la grande majorite des tours doit se conclure par un silence.
PROACTIF_INTERVALLE_MIN = int(os.environ.get("PROACTIF_INTERVALLE_MIN", "30"))
PROACTIF_MAX_PAR_JOUR = int(os.environ.get("PROACTIF_MAX_PAR_JOUR", "5"))
# Ne pas couper une conversation en cours.
PROACTIF_ECART_MIN_MIN = int(os.environ.get("PROACTIF_ECART_MIN_MIN", "45"))
# Heures de silence. Vides = desactivees (choix de l'utilisateur : il repondra le matin).
# Format "23:00" / "08:00".
PROACTIF_SILENCE_DEBUT = os.environ.get("PROACTIF_SILENCE_DEBUT", "").strip()
PROACTIF_SILENCE_FIN = os.environ.get("PROACTIF_SILENCE_FIN", "").strip()
# Backoff : apres N messages spontanes restes sans reponse, Christina se tait
# jusqu'a ce que l'utilisateur reprenne l'initiative.
PROACTIF_MAX_SANS_REPONSE = int(os.environ.get("PROACTIF_MAX_SANS_REPONSE", "2"))

# --- Partage du GPU ---
# La carte n'est pas dediee : Christina y cohabite avec les jeux et tout ce
# qui demande la 3D. Au-dela de ce seuil de VRAM occupee par d'AUTRES
# applications, elle se met en retrait — pas de tour de reflexion, et la place
# est rendue. Un bureau charge (navigateur, Wallpaper Engine, VS Code) tient
# dans 2 Go ; un jeu en prend 4 a 8.
VRAM_PRESSION_MO = int(os.environ.get("VRAM_PRESSION_MO", "4000"))
# Temps mort au bout duquel Whisper et Kokoro sont decharges.
VOIX_INACTIVITE_MIN = int(os.environ.get("VOIX_INACTIVITE_MIN", "15"))
# Periode du veilleur qui applique ces deux regles.
VEILLEUR_INTERVALLE_S = int(os.environ.get("VEILLEUR_INTERVALLE_S", "60"))

# --- Web Push (VAPID) ---
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:contact@example.invalid").strip()
# Interrupteur separe des cles : une instance de test doit pouvoir tourner avec
# le meme .env sans faire sonner le telephone de l'utilisateur.
PUSH_ACTIF = os.environ.get("PUSH_ACTIF", "1") == "1"


def check() -> list[str]:
    """Retourne la liste des problemes de configuration bloquants."""
    problems = []
    if not AUTH_TOKEN:
        problems.append(
            "AUTH_TOKEN est vide. Genere-le avec :\n"
            '    python -c "import secrets; print(secrets.token_urlsafe(32))"\n'
            "  puis colle-le dans .env"
        )
    elif len(AUTH_TOKEN) < 16:
        problems.append("AUTH_TOKEN fait moins de 16 caracteres, c'est trop court.")
    if not PERSONA_DIR.exists():
        problems.append(f"Dossier persona introuvable : {PERSONA_DIR}")
    return problems
