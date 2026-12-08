"""Vision : decrire une photo ou une video une fois pour toutes.

Le modele conversationnel est texte seul depuis qu'on l'a choisi pour la tenue
de la persona (qwen3:14b). Plutot que de faire cohabiter deux modeles en
VRAM — ce qui imposerait un dechargement/rechargement de 10 a 20 secondes a
chaque bascule, insupportable en conversation — le modele vision est appele
**une seule fois par media, au moment de l'envoi** :

1. le media arrive, le modele vision en produit une description factuelle ;
2. cette description est stockee definitivement a cote du fichier ;
3. Christina en discute a partir du texte.

Deux benefices : le swap de modele est paye une fois, dans un moment ou une
attente est naturelle ; et l'historique reste du texte pur, donc une photo
reste evocable des mois plus tard sans relancer la vision.

Contrepartie assumee : Christina ne voit pas les pixels, elle lit une
description. Pour une amie qui reagit a une photo, c'est suffisant.
"""

import asyncio
import base64
import json
import logging
import os
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import httpx

from . import config
from .proc import SANS_FENETRE

log = logging.getLogger("compagnon.vision")


class VisionError(RuntimeError):
    pass


_PROMPT_IMAGE = """Decris cette image en francais, de facon factuelle et detaillee.

Un autre modele lira ta description sans jamais voir l'image : elle doit se
suffire a elle-meme.

Couvre : le sujet principal, les personnes et ce qu'elles font, le lieu, le
moment de la journee, l'ambiance generale, les details notables, et tout texte
lisible.

Ecris un paragraphe continu, sans liste ni titre. N'invente rien : si un detail
est flou ou ambigu, dis-le."""

_PROMPT_VIDEO = """Voici {n} images extraites dans l'ordre chronologique d'une meme video.

Decris en francais ce que la video montre, en tenant compte de l'evolution
entre les images : le sujet, ce qui se passe, le lieu, l'ambiance.

Un autre modele lira ta description sans voir la video. Ecris un paragraphe
continu, sans liste. N'invente pas ce qui se passe entre les images."""


def _chercher_binaire(nom: str) -> str | None:
    """Localise ffmpeg/ffprobe sans dependre uniquement du PATH.

    Sur Windows, une installation fraiche par winget n'apparait dans le PATH
    que des processus demarres ensuite : un backend lance depuis un terminal
    ouvert avant l'installation ne verrait rien, et refuserait les videos alors
    que ffmpeg est bien la."""
    trouve = shutil.which(nom)
    if trouve:
        return trouve

    candidats = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / f"{nom}.exe",
        Path(r"C:\Program Files\ffmpeg\bin") / f"{nom}.exe",
        Path(r"C:\ffmpeg\bin") / f"{nom}.exe",
    ]
    for c in candidats:
        if c.is_file():
            return str(c)
    return None


@lru_cache(maxsize=4)
def chemin_binaire(nom: str) -> str | None:
    chemin = _chercher_binaire(nom)
    if chemin:
        log.info("%s : %s", nom, chemin)
    return chemin


def ffmpeg() -> str | None:
    return chemin_binaire(config.FFMPEG)


def ffprobe() -> str | None:
    return chemin_binaire(config.FFPROBE)


def ffmpeg_disponible() -> bool:
    return ffmpeg() is not None


async def _appeler_vision(prompt: str, images_b64: list[str]) -> str:
    payload = {
        "model": config.MODEL_VISION,
        "messages": [{"role": "user", "content": prompt, "images": images_b64}],
        "stream": False,
        # keep_alive court : on veut que le modele vision libere la VRAM
        # rapidement pour laisser la place au modele conversationnel.
        "keep_alive": "60s",
        "options": {"temperature": 0.2},
    }
    timeout = httpx.Timeout(connect=10.0, read=600.0, write=120.0, pool=10.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
            if resp.status_code != 200:
                detail = resp.text[:300]
                raise VisionError(
                    f"Le modele vision '{config.MODEL_VISION}' a repondu "
                    f"{resp.status_code}. Est-il telecharge "
                    f"(`ollama pull {config.MODEL_VISION}`) ? {detail}"
                )
            contenu = (resp.json().get("message") or {}).get("content", "").strip()
    except httpx.ConnectError as exc:
        raise VisionError(f"Ollama injoignable sur {config.OLLAMA_HOST}.") from exc
    except httpx.ReadTimeout as exc:
        raise VisionError(
            "Le modele vision n'a pas repondu a temps. Il est probablement en "
            "cours de chargement en VRAM : reessaie dans un instant."
        ) from exc

    if not contenu:
        raise VisionError("Le modele vision a renvoye une description vide.")
    return contenu


async def decrire_image(chemin: Path) -> str:
    b64 = base64.b64encode(chemin.read_bytes()).decode()
    log.info("description d'une image (%.1f Mo)", chemin.stat().st_size / 1_048_576)
    return await _appeler_vision(_PROMPT_IMAGE, [b64])


def _duree_video(chemin: Path) -> float:
    """Duree en secondes, 0 si indeterminable."""
    try:
        sortie = subprocess.run(
            [
                ffprobe(), "-v", "error", "-show_entries", "format=duration",
                "-of", "json", str(chemin),
            ],
            capture_output=True, text=True, timeout=60, check=True, **SANS_FENETRE,
        )
        return float(json.loads(sortie.stdout)["format"]["duration"])
    except Exception:  # noqa: BLE001
        return 0.0


def extraire_frames(chemin: Path, combien: int | None = None) -> list[Path]:
    """Echantillonnage uniforme sur la duree.

    Volontairement simple : uniforme plutot que detection de scenes. Sur une
    video personnelle de quelques dizaines de secondes, la difference ne
    justifie pas la complexite."""
    if not ffmpeg_disponible():
        raise VisionError(
            "ffmpeg est introuvable. Installe-le (`winget install "
            "Gyan.FFmpeg`) puis rouvre un terminal, ou renseigne FFMPEG dans "
            ".env avec le chemin complet."
        )

    combien = combien or config.VIDEO_FRAMES
    duree = _duree_video(chemin)
    dossier = Path(tempfile.mkdtemp(prefix="compagnon-frames-"))
    frames: list[Path] = []

    if duree <= 0:
        # Duree inconnue : on prend les premieres images disponibles.
        cible = dossier / "f%02d.jpg"
        subprocess.run(
            [
                ffmpeg(), "-v", "error", "-i", str(chemin),
                "-vf", "scale=768:-2", "-frames:v", str(combien),
                str(cible),
            ],
            capture_output=True, timeout=300, check=False, **SANS_FENETRE,
        )
        return sorted(dossier.glob("f*.jpg"))

    # On evite le tout premier et le tout dernier instant, souvent noirs.
    for i in range(combien):
        instant = duree * (i + 0.5) / combien
        cible = dossier / f"f{i:02d}.jpg"
        subprocess.run(
            [
                ffmpeg(), "-v", "error", "-ss", f"{instant:.2f}",
                "-i", str(chemin), "-frames:v", "1",
                "-vf", "scale=768:-2", str(cible),
            ],
            capture_output=True, timeout=120, check=False, **SANS_FENETRE,
        )
        if cible.exists() and cible.stat().st_size > 0:
            frames.append(cible)

    if not frames:
        raise VisionError("Aucune image n'a pu etre extraite de cette video.")
    return frames


def extraire_audio(chemin: Path) -> Path | None:
    """Extrait la piste audio en 16 kHz mono, le format qu'attend Whisper.

    Retourne None si la video est muette ou n'a pas de piste audio."""
    if not ffmpeg_disponible():
        return None

    cible = Path(tempfile.mkdtemp(prefix="compagnon-audio-")) / "piste.wav"
    resultat = subprocess.run(
        [
            ffmpeg(), "-v", "error", "-i", str(chemin),
            "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(cible),
        ],
        capture_output=True, timeout=300, check=False, **SANS_FENETRE,
    )
    if resultat.returncode != 0 or not cible.exists() or cible.stat().st_size < 1000:
        shutil.rmtree(cible.parent, ignore_errors=True)
        return None
    return cible


async def transcrire_piste(chemin: Path) -> str:
    """Transcrit la parole d'une video.

    C'est ce qui manquait le plus : une video ou quelqu'un parle etait decrite
    comme « une personne s'adresse a la camera », et tout le contenu se
    perdait. Whisper est deja charge, ffmpeg deja installe."""
    piste = await asyncio.to_thread(extraire_audio, chemin)
    if piste is None:
        log.info("video sans piste audio exploitable")
        return ""

    try:
        # Import tardif : vision est charge au demarrage, voice seulement
        # quand on en a besoin.
        from . import voice
        import numpy as np
        import wave

        with wave.open(str(piste), "rb") as w:
            brut = w.readframes(w.getnframes())
        audio = np.frombuffer(brut, dtype=np.int16).astype(np.float32) / 32768.0
        if len(audio) < 16000 * 0.5:
            return ""

        texte = await asyncio.to_thread(voice.transcrire, audio)
        if texte:
            log.info("piste audio transcrite (%d signes)", len(texte))
        return texte
    except Exception as exc:  # noqa: BLE001
        log.warning("transcription de la piste audio impossible : %s", str(exc)[:150])
        return ""
    finally:
        shutil.rmtree(piste.parent, ignore_errors=True)


async def decrire_video(chemin: Path) -> str:
    """Image et son.

    On ne melange pas les deux dans un meme prompt : le modele vision
    paraphraserait la transcription au lieu de decrire ce qu'il voit. Les deux
    sont produits separement puis juxtaposes, ce qui garde la parole exacte."""
    frames = await asyncio.to_thread(extraire_frames, chemin)
    log.info("%d image(s) extraite(s) de la video", len(frames))
    try:
        images = [base64.b64encode(f.read_bytes()).decode() for f in frames]
        visuel = await _appeler_vision(_PROMPT_VIDEO.format(n=len(images)), images)
    finally:
        shutil.rmtree(frames[0].parent, ignore_errors=True)

    parole = await transcrire_piste(chemin)
    if parole:
        return f"{visuel}\n\nCe qu'on entend dire dans la video : « {parole} »"
    return visuel


async def decrire(chemin: Path, kind: str) -> str:
    if kind == "video":
        return await decrire_video(chemin)
    return await decrire_image(chemin)
