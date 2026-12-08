"""Ce dont elle lui a deja parle d'elle-meme, et ce qui est clos.

Cas reel : une evaluation de japonais le 22/09. Vingt-six de ses trente
messages spontanes des quinze jours suivants y revenaient — quatre le jour
meme, puis deux par jour pendant une semaine — alors qu'il lui avait raconte
des le soir que ca s'etait bien passe, puis lui avait ecrit « tu boucles ».
Rien ne marquait un evenement comme suivi, et le prompt affirmait meme, pour
tout evenement passe, « tu ne lui as pas encore demande ».

Les regles :

- un evenement date se suit **une fois avant** (la veille ou le jour meme) et
  **une fois apres** (dans les trois jours). Le suivi d'apres saute s'il a
  deja ete raconte ;
- un evenement passe ne revient pas en message spontane : jamais s'il a ete
  raconte, pas avant deux semaines sinon ;
- un autre sujet de sa memoire ne revient pas en message spontane avant une
  semaine ;
- quand il revient apres une absence, une question sur un evenement deja
  raconte est retiree de sa premiere reponse (`sujets_clos`).

Tout se calcule a partir du log — messages et journal de proactivite — et
rien n'est stocke : c'est juste des la premiere lecture, historique anterieur
compris.

Le rattachement d'un message a un fait est lexical, donc grossier. Trois
revues contradictoires ont montre ou il cassait, d'ou ses precautions :

- un message ne porte que sur un fait qui existait deja quand elle l'a ecrit ;
- un suivi d'evenement qui ne nomme rien (« ca a marche hier ? ») porte sur
  les evenements proches ; il ne clot que s'il n'a vraiment aucun autre mot,
  et une relance « en suspens » sur un sujet hors memoire (« t'as repare ton
  velo ? ») ne touche a aucun evenement ;
- un salut n'est pas une reponse : « coucou » ne clot rien, ni « Hello
  comment tu vas ? » ; une reponse en plusieurs bulles est lue en entier ;
- il clot un evenement en le designant : par un mot propre a cet evenement
  — pas « Romsii », qu'il ecoute tous les jours, pour le concert de Romsii —
  ou, a defaut, mieux que tout autre fait ;
- les prefixes ne rapprochent que des abreviations connues (« math »,
  « eval ») : « colle » ne rejoint pas « collegue » ;
- une question n'est retiree que si elle reprend deux mots de l'evenement.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from . import db

# Fenetres de suivi d'un evenement, en jours par rapport a sa date.
AVANT = (-1, 0)
APRES = (1, 3)
# Un evenement passe et jamais raconte ne revient pas avant ce delai. C'est
# aussi la duree pendant laquelle une question sur un evenement raconte est
# retiree de ses reponses.
RETENUE_PASSE_J = 14
# Un autre sujet de sa memoire : une relance spontanee par semaine au plus.
RECUL_SUJET_J = 7
# Au-dela, deux messages n'appartiennent plus a la meme conversation. Meme
# seuil que le rappel de la derniere conversation (time_context).
COUPURE_S = 3 * 3600
# Ecart a partir duquel son message est une reprise apres absence : celui ou
# time_context rappelle la derniere conversation.
REPRISE_S = 4 * 3600
# Sa reponse a un message d'elle peut arriver tard : sur la vraie base, quatre
# reponses directes a une relance sur dix-sept sont arrivees apres plus de
# trois heures (jusqu'a huit). Au-dela de douze, ce n'est plus une reponse.
REPONSE_TARDIVE_S = 12 * 3600
# Sa reponse a un message de suivi, si elle est plus courte et n'apporte aucun
# mot nouveau, n'est qu'une reaction : « ca c'est grave bien passe », « c'est
# la 4eme fois que tu me demandes ».
REACTION_MAX = 60

# Mots trop courants pour designer un sujet. Un fait et un message qui ne
# partagent que « comment » ou « aujourd'hui » ne parlent pas de la meme chose.
_MOTS_VIDES = frozenset("""
    alors apres aussi autre autres avant avoir beaucoup chose choses comme
    comment dernier derniere depuis encore entre etait etre faire faisant fois
    journee jours matin mieux moment monde nouvelle nouvelles pendant pense
    pensees plutot pourquoi prevu prochain prochaine quand quelque sentiment
    impression surtout temps toujours trucs vraiment aujourd demain semaine
    soiree salut passe passee passees passes passer grave super genre juste
    toute toutes demande demandes demander coucou bonjour bonsoir hello
    lundi mardi mercredi jeudi vendredi samedi dimanche
    janvier fevrier avril juillet septembre octobre novembre decembre
""".split())
# Les mots de quatre lettres sont presque tous vides (pour, dans, bien) ;
# ceux-la designent un sujet. Ce sont aussi les seuls a rejoindre un mot plus
# long par prefixe : « math » et « mathematiques », « eval » et « evaluation ».
_COURTS = frozenset("math eval oral exam film site code note taff foot velo boxe yoga golf".split())


def _racine(mot: str) -> str:
    """Sans pluriel, tronque a six lettres : « colles » rejoint « colle »,
    « evaluations » rejoint « evaluation »."""
    if len(mot) > 4 and mot[-1] in "sx":
        mot = mot[:-1]
    return mot[:6]


@lru_cache(maxsize=4096)
def racines(texte: str) -> frozenset[str]:
    """Les mots porteurs d'un texte, sans accents ni pluriel, tronques."""
    t = unicodedata.normalize("NFKD", (texte or "").lower().replace("œ", "oe"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return frozenset(
        _racine(m) for m in re.findall(r"[a-z]{4,}", t)
        if (len(m) >= 5 or m in _COURTS) and m not in _MOTS_VIDES
    )


def _apparies(a: str, b: str) -> bool:
    court, long = sorted((a, b), key=len)
    return a == b or (court in _COURTS and long.startswith(court))


@lru_cache(maxsize=65536)
def communes(a: frozenset[str], b: frozenset[str]) -> frozenset[str]:
    """Les racines de `a` qui ont une correspondante dans `b`."""
    return frozenset(x for x in a if any(_apparies(x, y) for y in b))


# Les mots d'un suivi qui ne nomme rien : « t'as reussi ? », « ca a donne
# quoi ? », « tu t'en es bien sorti ? ».
_MOTS_DE_SUIVI = frozenset(_racine(m) for m in """
    reussi allait deroule donne sorti debrouille stresse resultat note verdict
    marche content difficile retour reponse avance
""".split())

_MOTS_DE_SALUT = (
    r"cou+cou+|salu+t+|he+y+|hel+o+|yo+|cc|slt|bonjour|bonsoir|wesh|re|all[oô]+"
    r"|christina|toi|et|ma|belle|(?:ça|ca|sa)\s*va(?:\s+bien)?|cv|tu\s+vas(?:\s+bien)?"
    r"|comment(?:\s+(?:ça|ca)\s+va|\s+tu\s+vas|\s+vas[\s-]tu)?|tu\s+re[çc]ois(?:\s+bien)?"
)
_SALUTATION = re.compile(rf"^\W*(?:(?:{_MOTS_DE_SALUT})(?:\W+|$))+$", re.I)


def est_salutation(texte: str) -> bool:
    """« coucou », « Hello comment tu vas ? », « Allô ? », « ça va ? »."""
    return bool(_SALUTATION.match(" ".join((texte or "").split())))


def date_evenement(fait: dict) -> date | None:
    try:
        return date.fromisoformat(fait.get("event_date") or "")
    except ValueError:
        return None


def fenetre(jour_evt: date, jour: date) -> str | None:
    """« avant », « apres » ou None si ce jour n'est pas un jour de suivi."""
    ecart = (jour - jour_evt).days
    if AVANT[0] <= ecart <= AVANT[1]:
        return "avant"
    if APRES[0] <= ecart <= APRES[1]:
        return "apres"
    return None


def _horodatage(iso: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat(iso or "")
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


@dataclass
class Lien:
    """Un message spontane rattache a un fait."""

    fait: dict
    force: int        # mots du fait repris ; 0 pour un suivi qui ne nomme rien
    certain: bool     # assez sur pour clore l'evenement
    creneau: bool     # consomme le creneau de suivi de l'evenement


@dataclass
class Suivi:
    """Instantane de ce qu'il faut pour juger : ses faits, les messages
    spontanes envoyes et la conversation, vus depuis `maintenant` (heure
    locale). Construit a la main pour rejouer le passe."""

    faits: list[dict]       # id, content, event_date, created_at
    envois: list[dict]      # id, at, declencheur, content
    messages: list[dict]    # id, at, role, content, proactif, reply_to
    maintenant: datetime
    _propres: dict = field(default_factory=dict, repr=False)

    @classmethod
    def charger(cls, maintenant: datetime | None = None, jours: int = 30) -> "Suivi":
        from .time_context import _tz

        maintenant = (maintenant or datetime.now(timezone.utc)).astimezone(_tz())
        depuis = (maintenant - timedelta(days=jours)).astimezone(timezone.utc)
        depuis_iso = depuis.isoformat(timespec="seconds")
        return cls(
            faits=db.get_facts(active_only=True, limit=500, sujet="ewen"),
            envois=[
                {**e, "at": _horodatage(e["created_at"])}
                for e in db.envois_spontanes_depuis(depuis_iso)
            ],
            messages=[
                {**m, "at": _horodatage(m["created_at"])}
                for m in db.messages_depuis(depuis_iso)
            ],
            maintenant=maintenant,
        )

    def _jour(self, d: datetime) -> date:
        return d.astimezone(self.maintenant.tzinfo).date()

    def propres(self, fait: dict) -> frozenset[str]:
        """Ses racines qu'aucun autre fait ne partage : « concert » pour le
        concert de Romsii, pas « Romsii », qu'il ecoute tous les jours."""
        if fait["id"] not in self._propres:
            autres = frozenset().union(*(
                racines(f["content"]) for f in self.faits if f["id"] != fait["id"]
            ))
            r = racines(fait["content"])
            self._propres[fait["id"]] = r - communes(r, autres)
        return self._propres[fait["id"]]

    def designe(self, texte: str, fait: dict) -> bool:
        """Le texte parle-t-il de ce fait-la ? Par un de ses mots propres, ou,
        s'il n'en a pas (des colles chaque semaine), par deux de ses mots et
        mieux que tout autre fait."""
        r = racines(texte)
        if communes(self.propres(fait), r):
            return True
        n = len(communes(racines(fait["content"]), r))
        return n >= 2 and all(
            len(communes(racines(f["content"]), r)) < n
            for f in self.faits if f["id"] != fait["id"]
        )

    # ------------------------------------------------------------ rattachement

    def liens(self, texte: str, declencheur: str | None, instant: datetime) -> list[Lien]:
        """Les faits dont parle un message spontane envoye (ou propose) a cet
        instant.

        Seulement les faits qui existaient deja : les relances en boucle sur
        une evaluation de japonais ne doivent pas consommer le suivi d'un
        oral de japonais appris le lendemain."""
        jour = self._jour(instant)
        faits = [
            f for f in self.faits
            if (cree := _horodatage(f.get("created_at"))) is None or cree <= instant
        ]
        r = racines(texte)
        liens = [
            Lien(f, len(c), True, True) for f in faits
            if (c := communes(racines(f["content"]), r))
        ]
        if liens and (declencheur != "evenement_date"
                      or any(date_evenement(l.fait) for l in liens)):
            return liens
        # Un suivi qui ne nomme aucun evenement. Declare suivi d'evenement, il
        # porte sur les evenements proches quels que soient ses mots (« ca a
        # marche hier ? », « l'algebre lineaire, ca a donne quoi hier ? ») ;
        # « en suspens », seulement s'il n'a pas d'autre mot que ceux d'un
        # suivi — « t'as repare ton velo ? » parle du velo, absent de sa
        # memoire, pas de l'entretien de la veille.
        que_du_suivi = not (r - _MOTS_DE_SUIVI)
        if declencheur == "evenement_date":
            declare = True
        elif declencheur == "en_suspens" and que_du_suivi:
            declare = False
        else:
            return liens
        proches = [
            f for f in faits if (d := date_evenement(f))
            and AVANT[0] <= (jour - d).days <= RETENUE_PASSE_J
        ]
        en_fenetre = [f for f in proches if fenetre(date_evenement(f), jour)]
        candidats = en_fenetre or proches
        meme_jour = len({f["event_date"] for f in candidats}) == 1
        # Il ne clot que declare, sans autre mot, et sans hesiter entre deux
        # evenements. Il consomme le creneau des qu'un evenement est en cours
        # de suivi : le modele a deja etiquete « en suspens » un suivi du
        # japonais (28/09).
        return liens + [
            Lien(f, 0, declare and que_du_suivi and len(candidats) == 1,
                 meme_jour and (declare or bool(en_fenetre)))
            for f in candidats
        ]

    def envois_sur(self, fait: dict, quoi: str = "tous") -> list[dict]:
        """Ses messages spontanes rattaches a ce fait : « tous », les
        « certains », ou ceux qui comptent pour son « creneau »."""
        return [
            e for e in self.envois
            if any(
                l.fait["id"] == fait["id"]
                and (quoi == "tous" or (l.certain if quoi == "certains" else l.creneau))
                for l in self.liens(e["content"], e["declencheur"], e["at"])
            )
        ]

    def _a_sa_reponse(self, i: int, fait: dict) -> bool:
        """Le message d'indice i, qui parle de ce fait, a-t-il eu sa reponse ?
        Il le cite ; ou son premier vrai message ensuite n'est pas sur un autre
        sujet de sa memoire. Un salut ne compte pas, ni la reponse d'elle a ce
        salut : « Hello comment tu vas ? », « ca va et toi ? », puis « bien !
        16/20 ». Un mot isole d'un autre fait ne suffit pas a l'en detourner :
        la memoire est pleine de mots generiques (« travaille », « anime »)."""
        m = self.messages[i]
        if any(n["role"] == "user" and n.get("reply_to") == m["id"]
               for n in self.messages[i + 1:]):
            return True
        salut = False
        for n in self.messages[i + 1:]:
            if (n["at"] - m["at"]).total_seconds() > REPONSE_TARDIVE_S:
                return False
            if n["role"] != "user":
                if salut and not n.get("proactif"):
                    salut = False
                    continue
                return False
            if est_salutation(n["content"]):
                salut = True
                continue
            r = racines(n["content"])
            ailleurs = any(
                (date_evenement(f) and communes(self.propres(f), r))
                or len(communes(racines(f["content"]), r)) >= 2
                for f in self.faits if f["id"] != fait["id"]
            )
            return not ailleurs or self.designe(n["content"], fait)
        return False

    # ------------------------------------------------------------ evenements

    def est_clos(self, fait: dict) -> bool:
        """Il en a ete question apres coup : il en a parle lui-meme, ou il a
        repondu a un message d'elle qui en parlait.

        Apres le jour meme seulement. Sans heure, on ne sait pas si ce qu'il
        en disait ce jour-la precedait l'evenement : le suivi du lendemain
        peut redemander une fois ce qu'il avait raconte le soir meme. Une
        fois, pas trente."""
        d = date_evenement(fait)
        if d is None:
            return False
        cree = _horodatage(fait.get("created_at"))
        lies = {e["id"] for e in self.envois_sur(fait, "certains")}
        for i, m in enumerate(self.messages):
            if self._jour(m["at"]) <= d:
                continue
            if m["role"] == "user":
                # Y compris le message qui a fait naitre le fait : « hier j'ai
                # eu mon permis » est deja le recit.
                if self.designe(m["content"], fait):
                    return True
                continue
            if cree and m["at"] < cree:
                continue
            if (m["id"] in lies or self.designe(m["content"], fait)) and self._a_sa_reponse(i, fait):
                return True
        return False

    def ouverts(self) -> list[tuple[dict, int]]:
        """Les evenements qu'elle peut suivre maintenant, avec leur ecart en
        jours (-1 demain, 0 aujourd'hui, 2 avant-hier)."""
        jour = self.maintenant.date()
        resultat = []
        for f in self.faits:
            d = date_evenement(f)
            creneau = fenetre(d, jour) if d else None
            if not creneau:
                continue
            if any(fenetre(d, self._jour(e["at"])) == creneau
                   for e in self.envois_sur(f, "creneau")):
                continue
            if creneau == "apres" and self.est_clos(f):
                continue
            resultat.append((f, (jour - d).days))
        return resultat

    # ------------------------------------------------------------ garde-fou

    def retenue(self, message: str, declencheur: str | None) -> str | None:
        """Raison de ne pas envoyer ce message spontane, ou None."""
        jour = self.maintenant.date()
        ouverts = {f["id"] for f, _ in self.ouverts()}
        if declencheur == "evenement_date" and not ouverts:
            # Rejeu reel, 30/09 : « tu as eu l'impression que ca allait ? »,
            # declare suivi d'evenement alors qu'aucun n'etait a suivre. Le
            # japonais, sans le nommer.
            return "aucun evenement a suivre en ce moment"
        liens = self.liens(message, declencheur, self.maintenant)
        if not liens:
            return None
        # Seuls comptent les faits que le message touche le plus : « bonne
        # chance pour ton oral de japonais » ne parle pas de l'evaluation
        # de japonais passee, « et ton evaluation de japonais ? » si.
        meilleure = max(l.force for l in liens)
        vises = [l.fait for l in liens if l.force == meilleure]
        if any(f["id"] in ouverts for f in vises):
            return None
        for f in vises:
            d = date_evenement(f)
            court = f["content"][:60]
            if d and fenetre(d, jour):
                return f"evenement deja suivi ({court})"
            if d and d < jour:
                if self.est_clos(f):
                    return f"evenement passe, deja raconte ({court})"
                if (jour - d).days <= RETENUE_PASSE_J:
                    return f"evenement passe ({court})"
            recul = self.maintenant - timedelta(days=RECUL_SUJET_J)
            if any(e["at"] >= recul for e in self.envois_sur(f)):
                return f"sujet deja aborde cette semaine ({court})"
        return None

    # ------------------------------------------------------------ journal

    def sujets(self, envoi: dict) -> list[dict]:
        vus, sujets = set(), []
        for l in self.liens(envoi["content"], envoi["declencheur"], envoi["at"]):
            if l.fait["id"] not in vus:
                vus.add(l.fait["id"])
                sujets.append(l.fait)
        return sujets

    def a_repondu(self, envoi: dict) -> bool:
        """Il a ecrit entre ce message spontane et le suivant."""
        suivant = next((e["at"] for e in self.envois if e["at"] > envoi["at"]), None)
        return any(
            m["role"] == "user" and m["at"] > envoi["at"]
            and (suivant is None or m["at"] < suivant)
            for m in self.messages
        )


def reponse_sans_nouvelle(texte: str, a_quoi: str, sujets: list[dict]) -> bool:
    """Sa reponse a un message de suivi n'est qu'une reaction : breve, et sans
    un mot que ni ce message, ni le sujet, ni le vocabulaire du suivi
    (« reussi », « passe ») ne contenaient. « j'ai ete malade toute la
    semaine » apporte quelque chose ; « ca c'est grave bien passe » non."""
    texte = " ".join((texte or "").split())
    if len(texte) >= REACTION_MAX:
        return False
    deja = racines(a_quoi) | _MOTS_DE_SUIVI
    for f in sujets:
        deja |= racines(f["content"])
    r = racines(texte)
    return not (r - communes(r, deja))


def sujets_clos(
    historique: list[dict], message_user: str = "", maintenant: datetime | None = None
) -> tuple[tuple[frozenset[str], frozenset[str]], ...]:
    """Les racines — toutes, et celles qui lui sont propres — de chaque
    evenement passe deja raconte, dans les deux dernieres semaines, quand il
    revient apres une absence ; sauf ceux dont il est en train de parler.

    Une question qui reprend deux mots de l'un d'eux, ou un mot propre et un
    mot de suivi (« reussi », « passe »), est retiree de sa reponse
    (`style.question_close`). Mesure sur la vraie base, l'utilisateur revenant
    apres six jours : 4 reponses sur 15 redemandaient comment s'etait passee
    l'evaluation de japonais, racontee le soir meme.

    Seulement a la reprise : c'est la que la question revenait. En pleine
    conversation, le filtre retirait surtout des questions legitimes — « tu
    comprends deja pas mal ? Ca te donne envie d'aller au Japon ? » pendant
    qu'il parlait d'un anime en VO. Deux mots et non un : « c'est une
    evaluation ecrite ou orale ? », sur un autre examen, ne redemande rien.
    Les affirmations passent toujours : se souvenir n'est pas redemander.

    « En train d'en parler » : son message et ceux des trois dernieres heures
    (un mot propre au fait, ou deux de ses mots), ce qu'il cite, et le message
    spontane auquel il repond (un mot suffit). Et la cloture doit preceder son message : s'il
    vient de le raconter, elle peut rebondir dessus."""
    debut = len(historique)
    while debut > 0 and historique[debut - 1].get("role") == "user":
        debut -= 1
    if debut >= len(historique):
        return ()
    t_debut = _horodatage(historique[debut].get("created_at"))
    # Ses relances, fraiches ou non, ne sont pas un echange : revenir apres six
    # jours en repondant a une relance de vingt minutes reste une reprise.
    j = debut - 1
    while j >= 0 and historique[j].get("proactif"):
        j -= 1
    t_avant = _horodatage(historique[j].get("created_at")) if j >= 0 else None
    if t_debut and t_avant and (t_debut - t_avant).total_seconds() < REPRISE_S:
        return ()

    s = Suivi.charger(maintenant)
    if t_debut:
        s.messages = [m for m in s.messages if m["at"] < t_debut]
    jour = s.maintenant.date()
    recul = s.maintenant - timedelta(seconds=COUPURE_S)
    siens = set(racines(message_user))
    cites: set[str] = set()
    for m in historique:
        quand = _horodatage(m.get("created_at"))
        if m.get("role") == "user" and quand and quand >= recul:
            siens |= racines(m.get("content") or "")
            cites |= racines(m.get("reply_to_content") or "")
    if debut > 0 and historique[debut - 1].get("proactif"):
        avant = historique[debut - 1]
        qa = _horodatage(avant.get("created_at"))
        if (qa and t_debut and (t_debut - qa).total_seconds() <= COUPURE_S
                and not est_salutation(historique[debut].get("content") or "")):
            cites |= racines(avant.get("content") or "")

    siens_f, cites_f = frozenset(siens), frozenset(cites)
    clos = []
    for f in s.faits:
        d = date_evenement(f)
        if d is None or not 0 < (jour - d).days <= RETENUE_PASSE_J:
            continue
        r = racines(f["content"])
        en_parle = communes(s.propres(f), siens_f) or len(communes(r, siens_f)) >= 2
        if len(r) < 2 or en_parle or communes(r, cites_f):
            continue
        if s.est_clos(f):
            clos.append((r, s.propres(f)))
    return tuple(clos)
