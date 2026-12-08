"""Verifie qu'un modele sait reellement decrire une image.

    python scripts/verifier_vision.py                 # MODEL_VISION du .env
    python scripts/verifier_vision.py qwen3.5:9b      # un candidat

Utile a chaque fois qu'on envisage de changer de modele : si le modele
conversationnel sait aussi voir, on supprime le second modele et le swap VRAM
qui va avec.

Genere une scene simple mais non ambigue (ciel, soleil, herbe, maison rouge a
toit sombre) et verifie que la description contient bien ces elements.
"""

import asyncio
import base64
import struct
import sys
import tempfile
import zlib
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, vision  # noqa: E402

ATTENDUS = ["maison", "ciel", "soleil", "herbe", "vert", "rouge", "toit"]


def generer_scene(chemin: Path, largeur=640, hauteur=480) -> None:
    lignes = []
    for y in range(hauteur):
        ligne = []
        for x in range(largeur):
            if y > hauteur * 0.7:
                px = (86, 145, 62)
            else:
                t = y / (hauteur * 0.7)
                px = (round(110 + 80 * t), round(170 + 50 * t), 235)
            if (x - 520) ** 2 + (y - 90) ** 2 < 45 ** 2:
                px = (255, 214, 74)
            if 200 <= x <= 400 and 220 <= y <= 340:
                px = (178, 58, 48)
            if 170 <= y < 222 and abs(x - 300) < (y - 168) * 2.4:
                px = (60, 45, 42)
            if 280 <= x <= 320 and 280 <= y <= 340:
                px = (72, 52, 40)
            if 225 <= x <= 265 and 245 <= y <= 285:
                px = (150, 205, 230)
            ligne.append(px)
        lignes.append(ligne)

    brut = b"".join(b"\x00" + b"".join(bytes(p) for p in l) for l in lignes)

    def chunk(t, d):
        return (
            struct.pack(">I", len(d)) + t + d
            + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", largeur, hauteur, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(brut, 6))
    png += chunk(b"IEND", b"")
    chemin.write_bytes(png)


async def main() -> int:
    modele = sys.argv[1] if len(sys.argv) > 1 else config.MODEL_VISION
    chemin = Path(tempfile.gettempdir()) / "verif-vision.png"
    generer_scene(chemin)
    print(f"Modele : {modele}")
    print(f"Image  : {chemin} ({chemin.stat().st_size / 1024:.0f} Ko)\n")

    payload = {
        "model": modele,
        "messages": [{
            "role": "user",
            "content": "Decris cette image en francais, en un paragraphe.",
            "images": [base64.b64encode(chemin.read_bytes()).decode()],
        }],
        "stream": False,
        "keep_alive": "60s",
        "options": {"temperature": 0.2},
        "think": False,
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as client:
        r = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        if r.status_code == 400:
            payload.pop("think")
            r = await client.post(f"{config.OLLAMA_HOST}/api/chat", json=payload)
        if r.status_code != 200:
            print(f"ECHEC {r.status_code} : {r.text[:400]}")
            print("\nCe modele ne sait probablement pas lire d'image.")
            return 1
        description = (r.json().get("message") or {}).get("content", "").strip()

    from app.llm import nettoyer_thinking
    description = nettoyer_thinking(description)
    print(description)

    trouves = [m for m in ATTENDUS if m in description.lower()]
    print(f"\nElements reconnus : {len(trouves)}/{len(ATTENDUS)}  {trouves}")
    manquants = [m for m in ATTENDUS if m not in trouves]
    if manquants:
        print(f"Manquants        : {manquants}")

    # En dessous de la moitie, le modele n'a pas vraiment vu l'image.
    ok = len(trouves) >= len(ATTENDUS) // 2
    print(f"\n{'OK' if ok else 'INSUFFISANT'} : {modele} "
          f"{'sait decrire une image' if ok else 'ne decrit pas correctement'}")
    print(f"\n(ffmpeg pour les videos : {'present' if vision.ffmpeg_disponible() else 'absent'})")
    return 0 if ok else 1


raise SystemExit(asyncio.run(main()))
