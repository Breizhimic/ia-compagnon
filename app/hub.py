"""Diffusion multi-appareils.

C'est ce qui fait que le PC et le telephone voient la meme conversation en
temps reel : tout evenement (message persiste, fragment de generation, fin de
generation) est diffuse a TOUTES les connexions actives, jamais seulement a
celle qui a envoye.

La reprise apres coupure reseau, elle, ne passe pas par ici : le client
redemande "tout ce qui a un id > N" a la reconnexion (voir db.get_after).
"""

import asyncio
import logging

from fastapi import WebSocket

log = logging.getLogger("compagnon.hub")


class Hub:
    def __init__(self) -> None:
        self._conns: set[WebSocket] = set()
        # WebSocket -> identifiant d'appareil, quand le client en annonce un.
        self._appareils: dict[WebSocket, str] = {}
        # WebSocket -> l'app est-elle au premier plan sur cet appareil.
        # Un onglet laisse ouvert sur le PC verrouille reste connecte des
        # heures : la connexion ne dit donc pas que l'utilisateur regarde, seule la
        # visibilite le dit.
        self._visibles: dict[WebSocket, bool] = {}
        self._lock = asyncio.Lock()
        # Un seul modele en VRAM : les generations sont serialisees.
        self.generation_lock = asyncio.Lock()

    async def add(
        self, ws: WebSocket, client_id: str | None = None, visible: bool = True
    ) -> None:
        async with self._lock:
            self._conns.add(ws)
            if client_id:
                self._appareils[ws] = client_id
            self._visibles[ws] = visible
        log.info("client connecte (%d actif(s))", len(self._conns))

    async def remove(self, ws: WebSocket) -> None:
        async with self._lock:
            self._conns.discard(ws)
            self._appareils.pop(ws, None)
            self._visibles.pop(ws, None)
        log.info("client deconnecte (%d actif(s))", len(self._conns))

    async def set_visible(self, ws: WebSocket, visible: bool) -> None:
        async with self._lock:
            if ws in self._conns:
                self._visibles[ws] = visible

    @property
    def count(self) -> int:
        return len(self._conns)

    @property
    def quelqu_un_regarde(self) -> bool:
        """Un appareil, n'importe lequel, a-t-il la conversation sous les yeux.

        Si oui, aucune notification ne part — vers aucun appareil. L'utilisateur lit le
        message la ou il est ; le faire sonner sur le PC pendant qu'il repond
        sur son telephone n'a aucun sens.

        La connexion seule ne suffit pas a conclure : un onglet oublie sur le
        PC verrouille reste connecte des heures, et il baillonnerait alors
        toute la proactivite. C'est la visibilite de la page qui tranche, et
        le client la signale a chaque changement."""
        return any(self._visibles.get(ws, False) for ws in self._conns)

    async def broadcast(self, payload: dict) -> None:
        """Envoie a tous. Une connexion morte est retiree sans casser les autres."""
        async with self._lock:
            targets = list(self._conns)
        dead = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._conns.discard(ws)
            log.info("%d connexion(s) morte(s) retiree(s)", len(dead))


hub = Hub()
