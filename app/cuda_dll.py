"""Rend les DLL CUDA visibles a CTranslate2 (faster-whisper) sur Windows.

Le GPU divise par cinq le temps de transcription, mais CTranslate2 a besoin de
cuBLAS et cuDNN. Sans le toolkit CUDA installe sur la machine, on les obtient
par pip (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`) — sauf qu'elles atterrissent
dans site-packages, hors du PATH.

Et depuis Python 3.8, une extension C n'utilise plus le PATH pour resoudre ses
DLL sur Windows : il faut declarer chaque repertoire avec os.add_dll_directory.
D'ou ce module, a appeler avant tout import de faster_whisper.
"""

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("compagnon.cuda")

_fait = False


def activer() -> list[str]:
    """Declare les repertoires de DLL CUDA. Retourne ceux qui ont ete ajoutes."""
    global _fait
    if _fait or sys.platform != "win32":
        return []

    racine = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    ajoutes, dossiers = [], []
    if racine.is_dir():
        for paquet in sorted(racine.iterdir()):
            dossier = paquet / "bin"
            if dossier.is_dir():
                dossiers.append(str(dossier))
                try:
                    os.add_dll_directory(str(dossier))
                except OSError:
                    pass
                ajoutes.append(paquet.name)

    # add_dll_directory ne suffit pas : cublas et cudnn sont des dependances
    # de ctranslate2.dll, resolues au chargement de celle-ci par l'ordre de
    # recherche standard de Windows — qui consulte le PATH, pas les
    # repertoires declares. D'ou le prefixage, obligatoirement avant l'import
    # de faster_whisper.
    if dossiers:
        os.environ["PATH"] = os.pathsep.join(dossiers) + os.pathsep + os.environ.get("PATH", "")

    _fait = True
    if ajoutes:
        log.info("DLL CUDA declarees : %s", ", ".join(ajoutes))
    return ajoutes
