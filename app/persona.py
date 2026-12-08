"""Chargement de la persona versionnee.

La persona vit dans persona/vN.md, sous git, jamais editee en place : toute
modification cree une nouvelle version. Chaque message assistant est stocke en
base avec la version qui l'a produit, ce qui permet de correler apres coup un
changement de comportement avec un changement de prompt.
"""

import re

from . import config

_cache: tuple[str, str] | None = None  # (version, texte)


def _available() -> list[tuple[int, str]]:
    """[(numero, nom_de_version), ...] trie par numero croissant."""
    found = []
    if not config.PERSONA_DIR.exists():
        return found
    for path in config.PERSONA_DIR.glob("v*.md"):
        m = re.fullmatch(r"v(\d+)", path.stem)
        if m:
            found.append((int(m.group(1)), path.stem))
    return sorted(found)


def load(force: bool = False) -> tuple[str, str]:
    """Retourne (version, texte). Vide PERSONA_VERSION = derniere version."""
    global _cache
    if _cache is not None and not force:
        return _cache

    versions = _available()
    if not versions:
        raise FileNotFoundError(
            f"Aucune persona trouvee dans {config.PERSONA_DIR} (attendu : v1.md, v2.md, ...)"
        )

    if config.PERSONA_VERSION:
        wanted = config.PERSONA_VERSION
        path = config.PERSONA_DIR / f"{wanted}.md"
        if not path.exists():
            raise FileNotFoundError(
                f"PERSONA_VERSION={wanted} demande mais {path} n'existe pas. "
                f"Disponibles : {', '.join(v for _, v in versions)}"
            )
    else:
        wanted = versions[-1][1]
        path = config.PERSONA_DIR / f"{wanted}.md"

    _cache = (wanted, path.read_text(encoding="utf-8").strip())
    return _cache


def version() -> str:
    return load()[0]


def text() -> str:
    return load()[1]
