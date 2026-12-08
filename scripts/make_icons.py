"""Genere les icones de la PWA a partir du logo Amadeus.

    python scripts/make_icons.py [chemin/vers/logo.png]

Par defaut : Icone/logo.png

Le PNG est decode et reecrit a la main (zlib + struct), sans Pillow. Le module
ecrivait deja des PNG de cette facon ; le decodage en est le miroir, et
l'operation ne se fait qu'au moment ou l'on change de logo. Ajouter trois
megaoctets de dependance pour trois executions par an ne se justifiait pas.

Le logo est pose sur un fond sombre, centre, et mis a l'echelle pour tenir dans
la zone sure d'une icone maskable : Android peut rogner jusqu'a 10 % de chaque
bord, et un motif qui touche les bords s'y fait amputer.
"""

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "icons"
LOGO_DEFAUT = ROOT / "Icone" / "logo.png"

# Fond : un bleu de nuit tres sombre, presque noir. Le logo est orange, et
# l'orange sur bleu profond est ce qui le detache le mieux.
FOND_HAUT = (0x14, 0x19, 0x24)
FOND_BAS = (0x0A, 0x0D, 0x14)

# Part du cote occupee par le logo dans sa plus grande dimension.
#
# Deux valeurs, parce que les deux usages n'ont pas les memes contraintes.
# Une icone ordinaire est affichee telle quelle : le logo peut respirer jusqu'au
# bord. Une icone *maskable* est rognee par le systeme, au pire par un cercle
# de 80 % de diametre. Pour ce logo, large de 1,46 fois sa hauteur, la
# demi-diagonale vaut 0,61 fois sa largeur : il faut donc l'inscrire dans
# 0,65 du cote pour qu'aucun angle ne soit ampute.
OCCUPATION = 0.86
OCCUPATION_MASKABLE = 0.65


# --------------------------------------------------------------------------
# Lecture d'un PNG
# --------------------------------------------------------------------------

def _defiltrer(brut: bytes, largeur: int, hauteur: int, canaux: int) -> bytearray:
    """Annule les filtres par ligne (specification PNG, section 9)."""
    pas = largeur * canaux
    sortie = bytearray(pas * hauteur)
    precedente = bytearray(pas)
    i = 0
    for y in range(hauteur):
        filtre = brut[i]
        i += 1
        ligne = bytearray(brut[i:i + pas])
        i += pas
        if filtre == 1:      # Sub
            for x in range(canaux, pas):
                ligne[x] = (ligne[x] + ligne[x - canaux]) & 0xFF
        elif filtre == 2:    # Up
            for x in range(pas):
                ligne[x] = (ligne[x] + precedente[x]) & 0xFF
        elif filtre == 3:    # Average
            for x in range(pas):
                gauche = ligne[x - canaux] if x >= canaux else 0
                ligne[x] = (ligne[x] + ((gauche + precedente[x]) >> 1)) & 0xFF
        elif filtre == 4:    # Paeth
            for x in range(pas):
                a = ligne[x - canaux] if x >= canaux else 0
                b = precedente[x]
                c = precedente[x - canaux] if x >= canaux else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                ligne[x] = (ligne[x] + pred) & 0xFF
        elif filtre != 0:
            raise ValueError(f"filtre PNG inconnu : {filtre}")
        sortie[y * pas:(y + 1) * pas] = ligne
        precedente = ligne
    return sortie


def lire_png(path: Path):
    """Retourne (largeur, hauteur, pixels RGBA a plat)."""
    donnees = path.read_bytes()
    if donnees[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path.name} n'est pas un PNG.")

    i = 8
    idat = bytearray()
    palette = b""
    transparence = b""
    largeur = hauteur = profondeur = type_couleur = entrelace = 0

    while i < len(donnees):
        (taille,) = struct.unpack(">I", donnees[i:i + 4])
        typ = donnees[i + 4:i + 8]
        corps = donnees[i + 8:i + 8 + taille]
        i += 12 + taille

        if typ == b"IHDR":
            largeur, hauteur, profondeur, type_couleur, _, _, entrelace = \
                struct.unpack(">IIBBBBB", corps)
        elif typ == b"PLTE":
            palette = corps
        elif typ == b"tRNS":
            transparence = corps
        elif typ == b"IDAT":
            idat += corps
        elif typ == b"IEND":
            break

    if profondeur != 8:
        raise ValueError(
            f"{path.name} est en {profondeur} bits par canal ; seul le 8 bits "
            "est gere. Reexporte le logo en PNG 8 bits."
        )
    if entrelace:
        raise ValueError(
            f"{path.name} est entrelace (Adam7). Reexporte-le sans entrelacement."
        )

    canaux = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(type_couleur)
    if canaux is None:
        raise ValueError(f"type de couleur PNG non gere : {type_couleur}")

    plat = _defiltrer(zlib.decompress(bytes(idat)), largeur, hauteur, canaux)

    # Tout est ramene en RGBA : le reste du script n'a plus qu'un cas a traiter.
    rgba = bytearray(largeur * hauteur * 4)
    for p in range(largeur * hauteur):
        src = p * canaux
        if type_couleur == 6:
            r, g, b, a = plat[src:src + 4]
        elif type_couleur == 2:
            r, g, b = plat[src:src + 3]
            a = 255
        elif type_couleur == 4:
            r = g = b = plat[src]
            a = plat[src + 1]
        elif type_couleur == 0:
            r = g = b = plat[src]
            a = 255
        else:  # palette
            idx = plat[src]
            r, g, b = palette[idx * 3:idx * 3 + 3]
            a = transparence[idx] if idx < len(transparence) else 255
        rgba[p * 4:p * 4 + 4] = bytes((r, g, b, a))

    return largeur, hauteur, rgba


# --------------------------------------------------------------------------
# Ecriture
# --------------------------------------------------------------------------

def ecrire_png(path: Path, taille: int, pixels) -> None:
    brut = b"".join(
        b"\x00" + b"".join(bytes(px) for px in ligne) for ligne in pixels
    )

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + typ
            + data
            + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", taille, taille, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(brut, 9))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)


# --------------------------------------------------------------------------
# Mise a l'echelle
# --------------------------------------------------------------------------

def redimensionner(src, sw: int, sh: int, dw: int, dh: int):
    """Filtre boite : chaque pixel de sortie moyenne le rectangle source qu'il
    recouvre, bords fractionnaires compris. C'est ce qui evite le crenelage
    quand on passe de cinq cents a cent quatre-vingts pixels.

    L'alpha est premultiplie pendant la moyenne. Sans cela, les pixels
    entierement transparents du logo — souvent noirs dans le fichier — se
    melangeraient au trace sur les bords et le cerneraient d'un lisere sombre."""
    sortie = bytearray(dw * dh * 4)
    for dy in range(dh):
        y0, y1 = dy * sh / dh, (dy + 1) * sh / dh
        for dx in range(dw):
            x0, x1 = dx * sw / dw, (dx + 1) * sw / dw
            r = g = b = a = poids_total = 0.0
            for y in range(int(y0), min(sh, int(y1) + 1)):
                wy = min(y + 1.0, y1) - max(float(y), y0)
                if wy <= 0:
                    continue
                for x in range(int(x0), min(sw, int(x1) + 1)):
                    wx = min(x + 1.0, x1) - max(float(x), x0)
                    if wx <= 0:
                        continue
                    w = wx * wy
                    p = (y * sw + x) * 4
                    alpha = src[p + 3] / 255.0
                    r += src[p] * alpha * w
                    g += src[p + 1] * alpha * w
                    b += src[p + 2] * alpha * w
                    a += src[p + 3] * w
                    poids_total += w
            if poids_total <= 0:
                continue
            moy_a = a / poids_total
            d = (dy * dw + dx) * 4
            if moy_a > 0.5:
                k = poids_total * (moy_a / 255.0)
                sortie[d] = min(255, round(r / k))
                sortie[d + 1] = min(255, round(g / k))
                sortie[d + 2] = min(255, round(b / k))
            sortie[d + 3] = round(moy_a)
    return sortie


# --------------------------------------------------------------------------
# Composition
# --------------------------------------------------------------------------

def composer(taille: int, logo, lw: int, lh: int):
    """Le logo, centre sur le fond degrade."""
    ox, oy = (taille - lw) // 2, (taille - lh) // 2
    lignes = []
    for y in range(taille):
        t = y / max(1, taille - 1)
        fr = FOND_HAUT[0] + (FOND_BAS[0] - FOND_HAUT[0]) * t
        fg = FOND_HAUT[1] + (FOND_BAS[1] - FOND_HAUT[1]) * t
        fb = FOND_HAUT[2] + (FOND_BAS[2] - FOND_HAUT[2]) * t
        ligne = []
        for x in range(taille):
            lx, ly = x - ox, y - oy
            if 0 <= lx < lw and 0 <= ly < lh:
                p = (ly * lw + lx) * 4
                a = logo[p + 3] / 255.0
                ligne.append((
                    round(fr + (logo[p] - fr) * a),
                    round(fg + (logo[p + 1] - fg) * a),
                    round(fb + (logo[p + 2] - fb) * a),
                ))
            else:
                ligne.append((round(fr), round(fg), round(fb)))
        lignes.append(ligne)
    return lignes


def main() -> None:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else LOGO_DEFAUT
    if not source.is_file():
        raise SystemExit(
            f"Logo introuvable : {source}\n"
            "Depose le fichier a cet endroit, ou passe son chemin en argument."
        )

    sw, sh, pixels = lire_png(source)
    print(f"  source : {source.name} ({sw}x{sh})")
    # Le logo n'occupe que 78 % du cote : c'est cette taille-la, et non 512,
    # qu'il faut atteindre sans agrandir.
    if max(sw, sh) < 512 * OCCUPATION:
        print("  attention : source trop petite, l'icone 512 sera un agrandissement")

    OUT.mkdir(parents=True, exist_ok=True)
    for nom, taille, part in (
        ("icon-192.png", 192, OCCUPATION),
        ("icon-512.png", 512, OCCUPATION),
        ("icon-512-maskable.png", 512, OCCUPATION_MASKABLE),
        ("apple-touch-icon.png", 180, OCCUPATION),
    ):
        echelle = taille * part / max(sw, sh)
        lw, lh = max(1, round(sw * echelle)), max(1, round(sh * echelle))
        logo = redimensionner(pixels, sw, sh, lw, lh)
        ecrire_png(OUT / nom, taille, composer(taille, logo, lw, lh))
        print(f"  {nom} ({taille}x{taille}, logo {lw}x{lh})")


if __name__ == "__main__":
    main()
