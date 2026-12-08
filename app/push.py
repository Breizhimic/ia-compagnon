"""Notifications Web Push.

C'est le seul canal qui atteint le telephone quand l'app est fermee : le
WebSocket ne sert que la conversation active. Sans push, la proactivite ne
sert a rien.

Sur iOS, tout ceci n'existe que si la PWA a ete ajoutee a l'ecran d'accueil.
"""

import asyncio
import json
import logging

from . import config, db

log = logging.getLogger("compagnon.push")

try:
    from pywebpush import WebPushException, webpush
    _DISPONIBLE = True
except ImportError:  # pragma: no cover
    _DISPONIBLE = False
    WebPushException = Exception  # type: ignore


def configure() -> bool:
    return bool(
        _DISPONIBLE
        and config.PUSH_ACTIF
        and config.VAPID_PUBLIC_KEY
        and config.VAPID_PRIVATE_KEY
    )


def _envoyer_un(sub: dict, charge: dict) -> tuple[bool, int | None]:
    """Envoi bloquant, appele dans un thread."""
    try:
        webpush(
            subscription_info={
                "endpoint": sub["endpoint"],
                "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
            },
            data=json.dumps(charge),
            vapid_private_key=config.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": config.VAPID_SUBJECT},
            ttl=86400,
        )
        return True, None
    except WebPushException as exc:  # type: ignore[misc]
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return False, code


async def envoyer_a_tous(
    titre: str, corps: str, msg_id: int | None = None, forcer: bool = False
) -> int:
    """Retourne le nombre d'envois reussis.

    Un appareil qui a la conversation ouverte n'est pas notifie : le message y
    apparait deja par le WebSocket, et une banniere par-dessus est du bruit.
    `forcer` court-circuite ce filtre, pour l'envoi de test."""
    if not configure():
        log.debug("push non configure, notification ignoree")
        return 0

    abonnements = db.get_subscriptions()
    if not abonnements:
        log.debug("aucun appareil abonne")
        return 0

    if not forcer:
        from .hub import hub  # import tardif : hub n'importe pas push

        # Un seul appareil qui regarde suffit a tout annuler. Filtrer appareil
        # par appareil, comme on le faisait d'abord, laissait le PC sonner
        # pendant que l'utilisateur repondait depuis son telephone : il a lu le message
        # a la seconde ou il est arrive, la notification n'a plus d'objet, ou
        # qu'elle sonne.
        if hub.quelqu_un_regarde:
            log.info("notification annulee : la conversation est ouverte quelque part")
            return 0

    charge = {
        "titre": titre,
        "corps": corps[:400],
        "msg_id": msg_id,
        "url": "/",
    }

    reussis = 0
    for sub in abonnements:
        ok, code = await asyncio.to_thread(_envoyer_un, sub, charge)
        if ok:
            reussis += 1
            db.touch_subscription(sub["endpoint"])
        elif code in (404, 410):
            # Abonnement revoque cote navigateur : on le retire.
            db.delete_subscription(sub["endpoint"])
            log.info("abonnement expire retire (%s)", code)
        else:
            log.warning("echec de l'envoi push (%s)", code)

    return reussis
