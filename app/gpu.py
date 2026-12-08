"""Surveillance de la VRAM : ne jamais disputer la carte a une autre application.

Le probleme est particulier a une machine personnelle. Sur un serveur, un
modele reside en memoire et c'est tres bien. Ici, la meme carte fait tourner
Christina et les jeux de l'utilisateur — et un 14B occupe 9,2 des 12 Go de la 4080.

Trois mecanismes, tous dans ce module :

1. **Mesurer ce que les autres consomment.** Windows en mode WDDM ne rapporte
   pas la VRAM par processus (`nvidia-smi` renvoie [N/A]). On procede donc par
   soustraction : total occupe, moins ce qu'Ollama declare tenir, moins nos
   modeles vocaux. Ce qui reste est le fait des autres applications.

2. **Se taire quand la carte est prise.** Au-dela d'un seuil, le tour de
   reflexion proactif est saute. Un bureau charge tient dans 2 Go ; un jeu en
   prend 4 a 8. La separation est nette.

3. **Rendre la place.** Ollama garde le modele trente minutes apres le dernier
   message. Si un jeu demarre pendant ce delai, on decharge sans attendre.
"""

import asyncio
import logging
import subprocess
import time

import httpx

from . import config
from .proc import SANS_FENETRE

log = logging.getLogger("compagnon.gpu")

# La mesure coute une centaine de millisecondes : on la garde quelques
# secondes plutot que de lancer nvidia-smi a chaque appel.
_CACHE_S = 5.0
_cache: tuple[float, tuple[int, int] | None] = (0.0, None)


def vram() -> tuple[int, int] | None:
    """(occupe, total) en Mo, ou None si la carte n'est pas interrogeable.

    None n'est pas une erreur : machine sans carte NVIDIA, pilote absent,
    execution dans un conteneur. Tout le module doit rester inoffensif dans ce
    cas — pas de carte a surveiller, donc rien a proteger."""
    global _cache
    age, valeur = _cache
    if time.monotonic() - age < _CACHE_S:
        return valeur

    mesure = None
    try:
        sortie = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, timeout=10, check=True, **SANS_FENETRE,
        )
        occupe, total = sortie.stdout.strip().splitlines()[0].split(",")
        mesure = (int(occupe.strip()), int(total.strip()))
    except Exception:  # noqa: BLE001
        pass

    _cache = (time.monotonic(), mesure)
    return mesure


async def vram_ollama_mo() -> int:
    """Ce qu'Ollama declare tenir en VRAM, tous modeles confondus."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{config.OLLAMA_HOST}/api/ps")
            resp.raise_for_status()
            modeles = resp.json().get("models", [])
    except Exception:  # noqa: BLE001
        return 0
    return round(sum(m.get("size_vram", 0) for m in modeles) / 1048576)


async def pression_externe_mo() -> int | None:
    """VRAM occupee par tout ce qui n'est pas nous.

    None si la carte n'est pas interrogeable."""
    mesure = vram()
    if mesure is None:
        return None
    occupe, _ = mesure

    from . import voice

    a_nous = await vram_ollama_mo() + voice.vram_estimee_mo()
    return max(0, occupe - a_nous)


async def carte_prise() -> tuple[bool, str]:
    """(prise, explication). Faux si la carte n'est pas interrogeable : sans
    mesure, on laisse Christina vivre sa vie plutot que de la baillonner."""
    externe = await pression_externe_mo()
    if externe is None:
        return False, ""
    if externe > config.VRAM_PRESSION_MO:
        return True, f"{externe} Mo pris par une autre application"
    return False, f"{externe} Mo pris par le reste du bureau"


async def decharger_ollama() -> bool:
    """Demande a Ollama de liberer immediatement la VRAM.

    `keep_alive: 0` sur une requete vide decharge sans rien generer."""
    if not await vram_ollama_mo():
        return False
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            await client.post(
                f"{config.OLLAMA_HOST}/api/generate",
                json={"model": config.MODEL, "keep_alive": 0},
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("dechargement d'Ollama impossible : %s", str(exc)[:120])
        return False
    log.info("modele decharge, la VRAM est rendue")
    return True


async def prechauffer() -> None:
    """Recharge le modele sans rien generer, pour que la reponse suivante
    n'attende pas les quinze secondes de chargement."""
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            await client.post(
                f"{config.OLLAMA_HOST}/api/generate",
                json={"model": config.MODEL, "keep_alive": config.KEEP_ALIVE},
            )
    except Exception as exc:  # noqa: BLE001
        log.debug("prechauffage manque : %s", str(exc)[:120])


# --------------------------------------------------------------------------
# Le veilleur
# --------------------------------------------------------------------------
# Une minute de temps mort ne justifie pas de decharger : on ne rend la place
# que si le vocal dort vraiment, ou si quelqu'un d'autre reclame la carte. Ce
# plancher protege aussi un appel en cours, ou la date d'usage se rafraichit a
# chaque tour de parole.
_PLANCHER_MIN = 2.0
# En dessous, l'utilisateur est probablement encore en train d'ecrire : on ne decharge
# pas le modele sous ses doigts, meme si un jeu vient de demarrer.
_CONVERSATION_RECENTE_MIN = 5.0


def _minutes_depuis_dernier_message() -> float:
    from datetime import datetime, timezone

    from . import db

    dernier = db.last_message_at()
    if dernier is None:
        return 1e9
    return (datetime.now(timezone.utc) - dernier).total_seconds() / 60


async def _un_tour() -> None:
    from . import voice

    prise, detail = await carte_prise()
    inactif = voice.inactif_depuis_min()

    # 1. Le vocal dort depuis longtemps : on rend sa VRAM.
    if inactif is not None and inactif >= config.VOIX_INACTIVITE_MIN:
        await asyncio.to_thread(voice.liberer)
        inactif = None

    if not prise:
        return

    # 2. Quelqu'un d'autre travaille la carte. On s'efface, sans couper une
    #    conversation ni un appel en cours.
    if inactif is not None and inactif >= _PLANCHER_MIN:
        log.info("%s : on libere les modeles vocaux", detail)
        await asyncio.to_thread(voice.liberer)

    from .hub import hub

    if hub.generation_lock.locked():
        return
    if _minutes_depuis_dernier_message() < _CONVERSATION_RECENTE_MIN:
        return
    if await vram_ollama_mo():
        log.info("%s : on rend la VRAM du modele", detail)
        await decharger_ollama()


async def boucle() -> None:
    """Tache de fond lancee au demarrage du backend."""
    if vram() is None:
        log.info("pas de carte NVIDIA interrogeable, veilleur inactif")
        return
    log.info(
        "veilleur GPU actif (seuil %d Mo, vocal libere apres %d min)",
        config.VRAM_PRESSION_MO, config.VOIX_INACTIVITE_MIN,
    )
    while True:
        await asyncio.sleep(config.VEILLEUR_INTERVALLE_S)
        try:
            await _un_tour()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("erreur dans le veilleur GPU")
