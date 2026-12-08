"""Genere une paire de cles VAPID pour les notifications Web Push.

    python scripts/make_vapid.py

Colle les deux lignes affichees dans .env. Les cles sont permanentes : les
regenerer invalide tous les abonnements existants, il faudra reautoriser les
notifications sur chaque appareil.
"""

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def main() -> int:
    cle = ec.generate_private_key(ec.SECP256R1())

    privee = cle.private_numbers().private_value.to_bytes(32, "big")
    publique = cle.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )

    print("A coller dans .env :\n")
    print(f"VAPID_PUBLIC_KEY={b64url(publique)}")
    print(f"VAPID_PRIVATE_KEY={b64url(privee)}")
    print("\nLa cle publique est aussi envoyee au navigateur pour l'abonnement.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
