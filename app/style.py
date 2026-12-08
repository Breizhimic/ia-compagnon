"""Post-traitement du style des reponses.

La persona demande qu'au plus un message sur trois se termine par une
question. Quatre versions successives n'ont pas suffi : le modele comprend la
regle, la reformule meme quand on l'interroge, mais ne la tient pas — le taux
mesure reste entre 40 et 50 %.

On applique donc la contrainte apres coup, ou elle est deterministe.

Deux precautions :

- **La decision est prise AVANT la generation**, a partir des derniers
  messages. Si une question est autorisee, le flux passe tel quel, sans
  retenue ni a-coup. Ce n'est que dans le cas contraire qu'on retient la
  phrase en cours, pour pouvoir la retirer sans qu'elle ait clignote a
  l'ecran.
- **Un message qui n'est QU'une question reste intact.** Le retirer ne
  laisserait rien, et une question seule est souvent la bonne reponse — c'est
  d'ailleurs ce qu'on attend d'elle apres un silence de plusieurs jours.

Les messages spontanes ne passent pas par ici : leur nature est justement
d'ouvrir sur une question.
"""

import re

FIN_DE_PHRASE = re.compile(r"[.!?…]+[\s\n]")

# Emojis et espaces de fin : ils masquent la ponctuation reelle. Sans ca,
# « t'etais passe ou ? 😄 » n'est pas vu comme une question, ni ici ni dans
# les mesures.
QUEUE_IGNORABLE = re.compile("[\\s\U0001F300-\U0001FAFF☀-➿←-⇿️]+$")


def decouper_phrases(texte: str) -> list[str]:
    """Decoupe en phrases en conservant la ponctuation."""
    return [p for p in re.split(r"(?<=[.!?…])\s+", texte.strip()) if p]


def finit_par_question(texte: str) -> bool:
    """Ignore les emojis de fin avant d'examiner la ponctuation."""
    return QUEUE_IGNORABLE.sub("", texte.rstrip()).endswith("?")


def question_autorisee(historique: list[dict]) -> bool:
    """Vrai si le prochain message a le droit de finir par une question.

    Regle : interdite seulement apres DEUX questions consecutives.

    La premiere version interdisait des qu'une des deux dernieres reponses en
    contenait une, ce qui plafonnait a un message sur trois. Le taux etait
    bon, la conversation mauvaise : quand l'utilisateur repondait longuement a une
    question, la relance naturelle etait coupee et il ne restait que
    « interessant ». On avait optimise la mesure au detriment de ce qu'elle
    mesurait.

    Bloquer la troisieme question d'affilee suffit a eviter l'interrogatoire,
    tout en laissant vivre un echange ou l'on se decouvre.

    Ses relances restees sans reponse ne comptent pas : le modele ne les voit
    pas (`time_context.relances_perimees`), et c'est apres elles que la
    consigne de reprise lui demande justement de poser la question. Cas reel,
    02/10/2026 : treize relances en fin de fil, et apres six jours de silence
    « salut. tu as dormi ? » devenait « salut. »."""
    from .time_context import relances_perimees

    perimees = relances_perimees(historique)
    siens = [
        m for i, m in enumerate(historique)
        if i not in perimees
        and m.get("role") == "assistant" and (m.get("content") or "").strip()
    ]
    deux_dernieres = siens[-2:]
    return not (
        len(deux_dernieres) == 2
        and all(finit_par_question(m["content"]) for m in deux_dernieres)
    )


# Reactions creuses : si c'est tout ce qui reste apres avoir retire la
# question, c'est que la question portait le message.
_UN_ACQUIESCEMENT = (
    r"(ah|oh|ok|okay|hm+|mdrr|haha|ouais|oui|non|bon|bien|ben|super|cool|"
    r"grave|interessant|intéressant|je vois|d'accord|c'est clair|carrement|"
    r"carrément|nice|right|i see|got it|yeah|yep|wow|interesting|"
    r"that's cool|makes sense|fair enough)"
)
# Plusieurs de suite : « ah ouais. », « ok cool », « haha ouais bien sur ».
_ACQUIESCEMENTS = re.compile(
    rf"^({_UN_ACQUIESCEMENT}[\s,.!…]*)+$", re.I
)


def retirer_question_finale(texte: str) -> str:
    """Retire la derniere phrase si c'est une question et qu'il reste autre
    chose de consistant. L'eventuel emoji de fin part avec elle.

    Deux garde-fous, l'un et l'autre appris a l'usage :

    - un message qui n'est QU'une question reste intact ;
    - si ce qui reste est un simple acquiescement, on ne retire rien. Sinon
      une reponse construite se reduisait a « interessant », ce qui est bien
      pire que la question de trop qu'on cherchait a eviter.
    """
    t = texte.strip()
    if not finit_par_question(t):
        return texte

    phrases = decouper_phrases(QUEUE_IGNORABLE.sub("", t))
    if len(phrases) < 2:
        # Le message entier est une question : on n'y touche pas.
        return texte

    reste = " ".join(phrases[:-1]).strip()
    if not reste:
        return texte
    if _ACQUIESCEMENTS.match(reste):
        return texte
    return reste


CONSIGNE_SANS_QUESTION = """## Pour ce message precis

Tu viens d'enchainer deux questions. Celui-ci ne doit pas se terminer par une
question : reagis a ce qu'il vient de dire, donne ton avis, releve un detail,
ou dis simplement quelque chose de court. Laisse-lui la main."""


class FiltrePhraseEnCours:
    """Retient la phrase en cours de generation.

    Utilise uniquement quand une question n'est pas autorisee. Les phrases
    completes sont diffusees au fil de l'eau ; seule la derniere reste en
    attente, et c'est l'evenement de fin qui fixe le contenu definitif."""

    def __init__(self) -> None:
        self._tampon = ""

    def __call__(self, morceau: str) -> str:
        self._tampon += morceau
        fin = 0
        for m in FIN_DE_PHRASE.finditer(self._tampon):
            fin = m.end()
        if fin <= 0:
            return ""
        sortie, self._tampon = self._tampon[:fin], self._tampon[fin:]
        return sortie

    def reste(self) -> str:
        return self._tampon

# --------------------------------------------------------------------------
# Le tic d'approbation
# --------------------------------------------------------------------------
# « <ce qu'il vient de dire>, c'est <adjectif> », enchaine deux ou trois fois.
# Releve sur la conversation reelle : « c'est bien » dans 19 de ses 73
# messages.
#
# Mesure decisive du 11/09/2026 : a persona et message identiques, six tirages
# donnent 0/6 avec un historique neutre et 6/6 avec un historique contenant ses
# propres messages a tic. **Le defaut se propage par l'historique, pas par le
# prompt** : le modele imite ce qu'il voit avant d'obeir a ce qu'on lui dit.
#
# D'ou la forme du correctif. Une regle de persona ne peut pas gagner contre
# quarante messages d'exemple contraire, et nommer le tic dans le prompt
# l'aggrave (mesure plus bas). Il faut agir sur ce que le modele voit, et
# empecher un nouveau message a tic d'entrer dans l'historique.

# Pas de consigne anti-tic. Deux formulations ont ete mesurees, six tirages
# chacune, sur un historique sature de ses propres messages a tic :
#
#   sans consigne                          tic 0/6
#   consigne citant la formule interdite   tic 2/6
#   consigne ne la citant pas              tic 3/6
#
# **Les deux consignes font pire que rien.** Et dans les trois cas, le message
# s'ouvre 6/6 par l'approbation : aucune instruction, ni dans la persona ni en
# fin de prompt, ne tient contre quarante messages d'exemple contraire.
#
# Ce qui marche est mecanique : agir sur ce que le modele voit de lui-meme, et
# sur ce qui entre dans l'historique. C'est la meme lecon que la persona ecrite
# sans accents, recopiee fidelement par le modele : **il imite ce qu'il voit
# avant d'obeir a ce qu'on lui dit.**
#
# Mesure du 13/09/2026, vingt reponses rejouees sur la vraie conversation
# de l'utilisateur (quarante messages de contexte), sortie brute du modele :
#
#                                   sans nettoyage   avec nettoyage
#   reponses contenant un gabarit       19/20             3/20
#   reponses faites que de gabarits      9/20             0/20
#   « c'est » au total                    41                9
#   echo de son « mdrr »                  4/20              0/20
#   repetition interne                    8/20              1/20


# --------------------------------------------------------------------------
# Le gabarit complet, et la boucle par l'historique
# --------------------------------------------------------------------------
# Retirer l'ouverture ne suffisait pas. En production sous v10 :
#
#   « y avait du monde chez toi, c'est clair. t'as pas eu de pause, c'est bien
#     vu. t'as bosse jusqu'a tard, c'est bien. »
#
# Aucune ouverture a couper, trois phrases-gabarit. L'unite du defaut n'est
# pas l'ouverture, c'est la **phrase** : « <ce qu'il a dit>, c'est <tiede> ».
#
# Et le levier principal n'est pas l'ecriture mais la lecture. La mesure qui a
# tout decide : historique neutre, 0/6 ; historique contenant ses messages a
# tic, 6/6. Le modele recopie ce qu'il voit. On nettoie donc d'abord ce qu'on
# lui montre — sans toucher a la base, qui reste le journal fidele.

# Seulement les approbations tiedes qui forment le tic. « genial » ou « super »
# devant une vraie bonne nouvelle sont une reaction, pas un reflexe.
_TIEDE = (
    r"(?:bien(?:\s+vu)?|clair|s[uû]r|cool|top|sympa|solide|chouette|"
    r"pas\s+mal|(?:un|une)\s+(?:bon|bonne)\s+[\w’'-]+)"
)
PHRASE_APPROBATION = re.compile(
    r"^\s*(?:(?:ouais|ouai|oui|ok|ah|bah)\s*[,.!]?\s*)?"
    r"(?:[^.!?…]{0,90},\s*)?"
    r"c[’']est\s+" + _TIEDE +
    r"(?:\s+(?:aussi|quand\s+m[eê]me|en\s+vrai))?"
    r"\s*[.!…]*\s*$",
    re.I,
)
# Une phrase qui n'est qu'un rire. Dans ses messages passes elle n'apporte
# rien au modele, sinon l'habitude d'ouvrir par la ; et renvoyee juste apres
# le « mdrr » de l'utilisateur, c'est un echo.
PHRASE_RIRE = re.compile(r"^\s*(?:m+d+r+|p+t+d+r+|ha(?:ha)+|lol)\s*[.!…]*\s*$", re.I)
MARQUEUR_RIRE = re.compile(r"\b(?:m+d+r+|p+t+d+r+|ha(?:ha)+|lol)\b", re.I)


def est_approbation(phrase: str) -> bool:
    return bool(PHRASE_APPROBATION.match(QUEUE_IGNORABLE.sub("", phrase)))


def _garder(texte: str, jeter) -> tuple[str, int]:
    """(texte sans les phrases jetees, nombre de phrases jetees)."""
    phrases = decouper_phrases(texte)
    gardees = [p for p in phrases if not jeter(p)]
    return " ".join(gardees), len(phrases) - len(gardees)


def _normaliser(texte: str) -> str:
    t = texte.lower().replace("’", "'")
    t = re.sub(r"[^\w' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------
# Les expressions usees
# --------------------------------------------------------------------------
# Le gabarit « c'est bien » a disparu (24 messages avant la v11, 0 sur 50
# apres). Mais la boucle s'est deplacee : sur les 50 messages suivants,
# « t'as raison » dans 11, « comme d'hab » dans 8, et « tu vas t'en sortir,
# comme d'hab » mot pour mot dans 7. Chaque tic retire laisse la place au
# suivant, parce que le mecanisme est toujours le meme : une tournure entre
# dans l'historique, et le modele la recopie.
#
# On ne poursuit donc plus les tics un par un. Un morceau de phrase — entre
# deux virgules ou deux points — qui revient dans au moins trois de ses
# messages recents est « use » : il est retire de ce que le modele voit, et de
# ce qu'elle ecrit. C'est un plafond, pas une interdiction : une fois sortie de
# la fenetre de contexte, l'expression redevient disponible. « t'as raison »
# reste possible de temps en temps ; c'est la repetition qui disparait.

SEUIL_USURE = 3
_SEP_SEGMENT = re.compile(r"\s*[,;]\s*")
_FIN_PHRASE_PONCT = re.compile(r"[.!?…]+[\s\U0001F300-\U0001FAFF☀-➿]*$")
# Les formules de salut et d'au revoir se repetent par nature : trois « bonne
# nuit » en trois soirs ne sont pas un tic.
_EXEMPTEES = {
    "bonne nuit", "à demain", "a demain", "salut", "coucou", "hello", "bonjour",
    "bonsoir", "merci", "bisous", "à plus", "a plus", "bonne journée",
    "bonne soirée",
}


def _norme_segment(segment: str) -> str:
    return _normaliser(segment).replace("d'habitude", "d'hab")


def _decouper_segments(phrase: str) -> tuple[list[str], str]:
    """(segments, ponctuation finale avec l'espace qui suit)."""
    fin = _FIN_PHRASE_PONCT.search(phrase)
    queue = fin.group(0) if fin else ""
    corps = phrase[: fin.start()] if fin else phrase
    return [x for x in _SEP_SEGMENT.split(corps) if x.strip()], queue


def expressions_usees(historique: list[dict], seuil: int = SEUIL_USURE) -> set[str]:
    """Les morceaux de phrase qu'elle a deja employes dans `seuil` messages."""
    compte: dict[str, int] = {}
    for m in historique:
        if m.get("role") != "assistant":
            continue
        vus = set()
        for phrase in decouper_phrases(m.get("content") or ""):
            segments, _ = _decouper_segments(phrase)
            vus.update(_norme_segment(x) for x in segments)
        for e in vus:
            if e:
                compte[e] = compte.get(e, 0) + 1
    return {e for e, n in compte.items() if n >= seuil and e not in _EXEMPTEES}


def retirer_usees(phrase: str, usees: set[str] | frozenset = frozenset()) -> str:
    """La phrase sans ses morceaux uses ; chaine vide s'il ne reste rien."""
    if not usees:
        return phrase
    segments, queue = _decouper_segments(phrase)
    gardes = [x.strip() for x in segments if _norme_segment(x) not in usees]
    if len(gardes) == len(segments):
        return phrase
    if not gardes:
        return ""
    return ", ".join(gardes) + (queue or "")


# Ce qui fait d'une question une redemande : « comment tu t'es sorti de
# l'evaluation ? » ne reprend qu'un mot de l'evenement, mais demande l'issue.
_MARQUEUR_SUIVI = re.compile(
    r"\b(?:pass[ée]+e?s?|r[ée]ussie?s?|sortie?s?|d[ée]brouill\w*|d[ée]roul\w*"
    r"|r[ée]sultats?|notes?|verdict|donn[ée] quoi)\b",
    re.I,
)


def question_close(
    phrase: str, clos: tuple[tuple[frozenset[str], frozenset[str]], ...]
) -> bool:
    """Une question sur un evenement passe deja raconte (`suivi.sujets_clos`) :
    elle reprend deux de ses mots, ou un mot qui lui est propre et demande
    l'issue. Deux mots de l'evenement, pas de la phrase : « Japon » et
    « japonais » n'en font qu'un. Propre : « tu passes ton oral de japonais
    demain ? » ne redemande pas l'evaluation de japonais passee.

    Mesure du 02/10/2026, retour apres six jours : avec les deux mots seuls,
    « comment tu t'es sorti de l'evaluation ? » passait."""
    if not clos or not phrase.rstrip().endswith("?"):
        return False
    from .suivi import communes, racines

    r = racines(phrase)
    return any(
        len(communes(c, r)) >= 2 or (communes(p, r) and _MARQUEUR_SUIVI.search(phrase))
        for c, p in clos
    )


def _nettoyer(texte: str, message_user: str, usees, clos=()) -> str:
    """Phrases-gabarit, echo du rire, morceaux uses, questions sur un sujet
    clos : tout ce qui ne doit ni s'afficher ni entrer dans le journal. Peut
    rendre une chaine vide."""
    echo = bool(MARQUEUR_RIRE.search(message_user or ""))
    sortie = []
    for i, p in enumerate(decouper_phrases(texte)):
        if est_approbation(p) or question_close(p, clos) or (
            echo and i == 0 and PHRASE_RIRE.match(p)
        ):
            continue
        p = retirer_usees(p, usees)
        if p.strip():
            sortie.append(p.strip())
    return " ".join(sortie)


def retirer_approbations(
    texte: str, message_user: str = "", usees: set[str] | frozenset = frozenset(),
    clos: tuple[frozenset[str], ...] = (),
) -> str:
    """Le texte nettoye, s'il reste autre chose ; sinon le texte intact, et
    c'est a l'appelant de regenerer."""
    propre = _nettoyer(texte, message_user, usees, clos)
    return propre if propre.strip() else texte


def que_des_approbations(
    texte: str, message_user: str = "", usees: set[str] | frozenset = frozenset(),
    clos: tuple[frozenset[str], ...] = (),
) -> bool:
    """Plus rien ne reste une fois le nettoyage fait."""
    return bool(texte.strip()) and not _nettoyer(texte, message_user, usees, clos).strip()


def trop_proche(a: str, b: str) -> bool:
    """Deux formulations quasi identiques.

    Egalite apres normalisation, inclusion de l'une dans l'autre (« t'etais
    passe ou ? » dans « t'etais passe ou ? ca fait 12h »), ou deux tiers de mots
    en commun sur des messages courts."""
    na, nb = _normaliser(a), _normaliser(b)
    if not na or not nb:
        return False
    if na == nb or (len(na) >= 8 and na in nb) or (len(nb) >= 8 and nb in na):
        return True
    ma, mb = set(na.split()), set(nb.split())
    if min(len(ma), len(mb)) < 3:
        return False
    return len(ma & mb) / len(ma | mb) >= 0.66


def nettoyer_historique(historique: list[dict]) -> list[dict]:
    """Ce que le modele voit de ses propres messages passes.

    - les phrases-gabarit, les rires isoles et les morceaux uses sont retires ;
    - un message qui n'etait que ca disparait du contexte ;
    - un message quasi identique a l'un de ses precedents aussi : quatre
      « t'etais passe ou ? » d'affilee sont quatre exemples a recopier, un seul
      suffit a lui rappeler qu'elle a deja relance.

    Les messages de l'utilisateur ne sont jamais touches. La base non plus : on filtre
    une copie, au moment de construire le prompt."""
    usees = expressions_usees(historique)
    sortie: list[dict] = []
    siens: list[str] = []
    for m in historique:
        if m.get("role") != "assistant":
            sortie.append(m)
            continue
        texte = m.get("content") or ""
        propre = " ".join(
            x.strip() for x in (
                retirer_usees(p, usees) for p in decouper_phrases(texte)
                if not (est_approbation(p) or PHRASE_RIRE.match(p))
            ) if x.strip()
        )
        if not propre.strip() and not m.get("media_description"):
            continue
        if propre.strip() and any(trop_proche(propre, s) for s in siens):
            continue
        siens.append(propre)
        sortie.append({**m, "content": propre})
    return sortie


class FiltreApprobations:
    """N'affiche que ce qui entrera dans le journal.

    Retient chaque phrase jusqu'a sa ponctuation finale, puis la jette, la
    laisse passer, ou la laisse passer amputee de ses morceaux uses. Une reponse
    qui ne contenait que ca n'affiche donc rien : elle peut etre regeneree sans
    avoir clignote a l'ecran."""

    def __init__(
        self, message_user: str = "", usees: set[str] | frozenset = frozenset(),
        clos: tuple[frozenset[str], ...] = (),
    ) -> None:
        self._tampon = ""
        self._echo = bool(MARQUEUR_RIRE.search(message_user or ""))
        self._tete = True
        self._usees = usees
        self._clos = clos

    def _garder(self, phrase: str) -> str:
        tete, self._tete = self._tete, False
        if est_approbation(phrase) or question_close(phrase, self._clos) or (
            self._echo and tete and bool(PHRASE_RIRE.match(phrase))
        ):
            return ""
        propre = retirer_usees(phrase.rstrip(), self._usees)
        if not propre.strip():
            return ""
        return propre + phrase[len(phrase.rstrip()):]

    def __call__(self, morceau: str) -> str:
        self._tampon += morceau
        sortie = []
        while True:
            m = FIN_DE_PHRASE.search(self._tampon)
            if not m:
                break
            phrase, self._tampon = self._tampon[:m.end()], self._tampon[m.end():]
            sortie.append(self._garder(phrase))
        return "".join(sortie)

    def reste(self) -> str:
        reste, self._tampon = self._tampon, ""
        return self._garder(reste) if reste.strip() else ""
