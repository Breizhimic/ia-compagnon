"""Valide la chaine vocale et mesure ses latences.

    python scripts/verifier_voix.py
    python scripts/verifier_voix.py --whisper small

Boucle de verification : Kokoro prononce une phrase francaise, Whisper la
retranscrit, on compare. Si le texte revient correct, les deux moities de la
chaine fonctionnent — et on connait le budget de latence de chacune.

La cible du projet est d'environ une seconde entre la fin de la phrase de l'utilisateur
et le premier son de la reponse. Ce budget se repartit entre la transcription,
la generation du premier morceau de reponse, et la synthese de la premiere
phrase.
"""

import argparse
import difflib
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PHRASES = [
    "Salut, ça va ? J'ai passé une drôle de journée au boulot aujourd'hui.",
    "Tu crois que je devrais relancer le recruteur ou attendre encore un peu ?",
]


def separateur(titre: str) -> None:
    print("\n" + "=" * 70)
    print(titre)
    print("=" * 70)


def ressemblance(a: str, b: str) -> float:
    def normaliser(t: str) -> str:
        return "".join(c.lower() for c in t if c.isalnum() or c.isspace()).split().__str__()
    return difflib.SequenceMatcher(None, normaliser(a), normaliser(b)).ratio()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--whisper", default="small",
                        help="taille du modele Whisper (tiny, base, small, medium)")
    parser.add_argument("--voix", default="ff_siwis", help="voix Kokoro")
    args = parser.parse_args()

    from app import config, cuda_dll  # noqa: E402

    ajoutes = cuda_dll.activer()
    if ajoutes:
        print(f"DLL CUDA declarees : {', '.join(ajoutes)}")

    modele_kokoro = ROOT / "models" / "kokoro-v1.0.onnx"
    voix_kokoro = ROOT / "models" / "voices-v1.0.bin"
    if not modele_kokoro.exists() or not voix_kokoro.exists():
        print(f"Modeles Kokoro absents de {ROOT / 'models'}.")
        print("Telecharge kokoro-v1.0.onnx et voices-v1.0.bin depuis")
        print("https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0")
        return 1

    # ---------- TTS ----------
    separateur("Synthese vocale (Kokoro)")
    from kokoro_onnx import Kokoro

    t = time.time()
    kokoro = Kokoro(str(modele_kokoro), str(voix_kokoro))
    print(f"  chargement : {time.time() - t:.1f} s")

    audios = []
    for phrase in PHRASES:
        t = time.time()
        try:
            echantillons, taux = kokoro.create(
                phrase, voice=args.voix, speed=1.0, lang="fr-fr"
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  ECHEC de la synthese : {exc}")
            return 1
        duree_audio = len(echantillons) / taux
        genere_en = time.time() - t
        print(f"\n  « {phrase} »")
        print(f"    {duree_audio:.1f} s d'audio produits en {genere_en:.2f} s "
              f"(x{duree_audio / genere_en:.1f} temps reel, {taux} Hz)")
        audios.append((phrase, np.asarray(echantillons, dtype=np.float32), taux))

    # ---------- STT ----------
    separateur(f"Transcription (faster-whisper {args.whisper})")
    from faster_whisper import WhisperModel

    for device, calcul in (("cuda", "int8_float16"), ("cpu", "int8")):
        try:
            t = time.time()
            modele = WhisperModel(args.whisper, device=device, compute_type=calcul)
            print(f"\n  [{device}] charge en {time.time() - t:.1f} s")
        except Exception as exc:  # noqa: BLE001
            print(f"\n  [{device}] indisponible : {str(exc)[:120]}")
            continue

        for phrase, echantillons, taux in audios:
            audio = echantillons
            if taux != 16000:
                # Whisper attend du 16 kHz : reechantillonnage lineaire, suffisant.
                cible = int(len(audio) * 16000 / taux)
                audio = np.interp(
                    np.linspace(0, len(audio), cible, endpoint=False),
                    np.arange(len(audio)), audio,
                ).astype(np.float32)

            t = time.time()
            try:
                segments, _ = modele.transcribe(
                    audio, language="fr", beam_size=1, vad_filter=True
                )
                # La transcription est paresseuse : l'erreur ne surgit qu'ici.
                texte = " ".join(s.text for s in segments).strip()
            except Exception as exc:  # noqa: BLE001
                print(f"    ECHEC a l'inference : {str(exc)[:160]}")
                if "cublas" in str(exc).lower() or "cudnn" in str(exc).lower():
                    print("      -> DLL CUDA manquantes. Essaie :")
                    print("         pip install nvidia-cublas-cu12 nvidia-cudnn-cu12")
                break
            duree = time.time() - t
            score = ressemblance(phrase, texte)
            duree_audio = len(audio) / 16000
            print(f"    {duree:.2f} s pour {duree_audio:.1f} s d'audio "
                  f"(x{duree_audio / duree:.1f})  ressemblance {score:.0%}")
            print(f"      -> {texte}")
        del modele

    separateur("Budget de latence")
    print("  Cible : environ 1 s entre la fin de la phrase et le premier son.")
    print("  Elle se decompose en transcription + premier fragment du LLM +")
    print("  synthese de la premiere phrase. Les chiffres ci-dessus donnent")
    print("  les deux extremites ; le LLM tourne autour de 35 tokens/s.")
    print(f"\n  Modele conversationnel configure : {config.MODEL}")
    return 0


raise SystemExit(main())
