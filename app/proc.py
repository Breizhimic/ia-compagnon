"""Lancer un binaire externe sans faire clignoter de console.

Depuis que le backend demarre par le Planificateur de taches, il tourne sous
`pythonw.exe` — donc sans console attachee. Windows en cree alors une **par
appel** de sous-processus : une fenetre noire qui apparait et disparait a
chaque mesure de `nvidia-smi`, soit toutes les minutes. Invisible en
developpement, ou le backend tourne dans un terminal qui lui prete la sienne.

`CREATE_NO_WINDOW` supprime cette creation. Le drapeau n'existe que sur
Windows, d'ou le dictionnaire vide ailleurs.
"""

import subprocess
import sys

SANS_FENETRE: dict = (
    {"creationflags": subprocess.CREATE_NO_WINDOW}
    if sys.platform == "win32"
    else {}
)
