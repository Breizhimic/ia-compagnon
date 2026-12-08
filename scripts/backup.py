"""Sauvegarde a chaud de la base.

La memoire est le produit : un SQLite corrompu = amnesie totale. On utilise
l'API de backup en ligne de SQLite (et pas une copie de fichier), qui est sure
meme pendant que le backend ecrit.

Usage :
    python scripts/backup.py [--keep 30]

A planifier une fois par nuit — voir README (Planificateur de taches Windows).
"""

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402

BACKUP_DIR = ROOT / "backups"


def backup(keep: int) -> int:
    src = Path(config.DB_PATH)
    if not src.exists():
        print(f"Aucune base a sauvegarder ({src})")
        return 1

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"compagnon-{stamp}.db"

    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dest)
    try:
        with target:
            source.backup(target)
    finally:
        source.close()
        target.close()

    size_mb = dest.stat().st_size / 1_048_576
    print(f"Sauvegarde : {dest.name} ({size_mb:.2f} Mo)")

    archives = sorted(BACKUP_DIR.glob("compagnon-*.db"))
    for old in archives[:-keep] if keep > 0 else []:
        old.unlink()
        print(f"Supprime : {old.name}")

    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", type=int, default=30, help="nombre de sauvegardes conservees")
    args = parser.parse_args()
    raise SystemExit(backup(args.keep))
