"""Bearer token.

Tailscale protege le reseau, pas l'application : ce token couvre le jour ou un
appareil de plus rejoint le tailnet, ou si le tailnet est partage.
"""

import secrets

from fastapi import Header, HTTPException

from . import config


def verify(token: str | None) -> bool:
    if not token or not config.AUTH_TOKEN:
        return False
    # compare_digest : evite de fuiter la longueur du token par timing
    return secrets.compare_digest(token, config.AUTH_TOKEN)


async def require_auth(authorization: str | None = Header(default=None)) -> None:
    """Dependance FastAPI pour les routes HTTP."""
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not verify(token):
        raise HTTPException(status_code=401, detail="Token invalide ou absent")
