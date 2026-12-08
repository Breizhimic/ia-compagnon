"""Verifie les regles de suivi des sujets (app/suivi.py) sur des cas ecrits.

    python scripts/verifier_suivi.py

Sans base ni modele : chaque cas construit sa memoire et sa conversation. Les
cas viennent de la vraie boucle sur l'evaluation de japonais (22/09/2026) et
de la revue du correctif, qui a trouve ou les premieres regles bloquaient un
suivi legitime ou en laissaient passer un de trop.
"""

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app import memory, style, suivi, time_context  # noqa: E402

TZ = ZoneInfo("Europe/Paris")
echecs = 0


def t(texte: str) -> datetime:
    """« 2026-09-23 19:53 », heure de Paris."""
    return datetime.fromisoformat(texte).replace(tzinfo=TZ)


def fait(fid, content, event_date=None, cree="2026-09-01 00:00"):
    return {"id": fid, "content": content, "event_date": event_date,
            "created_at": t(cree).isoformat()}


class Fil:
    """Une conversation : ses messages et les messages spontanes."""

    def __init__(self):
        self.messages, self.envois = [], []

    def lui(self, quand, texte, reply_to=None):
        self._ajout(quand, "user", texte, reply_to=reply_to)
        return self

    def elle(self, quand, texte):
        self._ajout(quand, "assistant", texte)
        return self

    def spontane(self, quand, texte, declencheur):
        m = self._ajout(quand, "assistant", texte, proactif=1)
        self.envois.append({"id": m["id"], "at": m["at"], "content": texte,
                            "declencheur": declencheur})
        return self

    def _ajout(self, quand, role, texte, proactif=0, reply_to=None):
        m = {"id": len(self.messages) + 1, "at": t(quand), "role": role,
             "content": texte, "proactif": proactif, "reply_to": reply_to,
             "created_at": t(quand).isoformat()}
        self.messages.append(m)
        return m

    def suivi(self, faits, maintenant):
        quand = t(maintenant)
        s = suivi.Suivi(faits=faits, envois=[e for e in self.envois if e["at"] <= quand],
                        messages=[m for m in self.messages if m["at"] <= quand],
                        maintenant=quand)
        # Les fonctions qui chargent depuis la base recoivent cet instantane.
        suivi.Suivi.charger = classmethod(lambda cls, maintenant=None, jours=30: s)
        return s


def verifier(nom, obtenu, attendu):
    global echecs
    ok = obtenu == attendu
    echecs += not ok
    print(f"  {'ok ' if ok else 'ECHEC'}  {nom}" + ("" if ok else f"\n         obtenu {obtenu!r}, attendu {attendu!r}"))


JAPONAIS = fait(44, "Il a une évaluation en Japonais le 2026-09-22", "2026-09-22", "2026-09-17 21:30")


def boucle_japonais() -> Fil:
    """La vraie sequence, resserree."""
    return (Fil()
            .lui("2026-09-17 21:22", "mais faut que je révise mardi prochain j'ai une évaluation en Japonais")
            .spontane("2026-09-22 09:04", "alors, l'évaluation en japonais ?", "evenement_date")
            .lui("2026-09-22 09:05", "Je l'aurai passé se soir à 20h15")
            .lui("2026-09-22 23:44", "Oe je pense l'avoir plutôt très bien réussi")
            .spontane("2026-09-23 08:15", "alors, comment s'est passée l'évaluation de japonais ?", "evenement_date")
            .spontane("2026-09-23 21:13", "t'as encore des pensées sur l'évaluation ?", "evenement_date")
            .lui("2026-09-23 21:53", "ça c'est grave bien passé")
            .elle("2026-09-23 21:53", "ah, tant mieux.")
            .spontane("2026-09-25 20:56", "alors, l'évaluation en japonais du 22, comment ça s'est passée ?", "evenement_date")
            .lui("2026-09-26 00:26", "C'est la 4eme fois que tu me demande"))


print("La boucle reelle")
fil = boucle_japonais()
s = fil.suivi([JAPONAIS], "2026-09-23 08:00")
verifier("le lendemain matin, le suivi d'apres est ouvert (une fois)", [f["id"] for f, _ in s.ouverts()], [44])
s = fil.suivi([JAPONAIS], "2026-09-23 12:00")
verifier("une fois envoye, il ne l'est plus", s.ouverts(), [])
verifier("redemander le meme jour est retenu", bool(s.retenue("t'as réussi ton évaluation en japonais ?", "evenement_date")), True)
s = fil.suivi([JAPONAIS], "2026-09-24 10:00")
verifier("raconte apres sa reponse du 23 : clos", s.est_clos(JAPONAIS), True)
s = fil.suivi([JAPONAIS], "2026-09-30 10:00")
verifier("le 30/09, le japonais nomme est retenu", bool(s.retenue("le japonais, ça s'est bien passé ?", "evenement_date")), True)
verifier("... meme etiquete en_suspens", bool(s.retenue("le japonais, ça s'est bien passé ?", "en_suspens")), True)
verifier("... et sans le nommer", bool(s.retenue("tu as eu l'impression que ça allait ?", "en_suspens")), True)
verifier("un autre sujet passe", s.retenue("tu bosses toujours sur ton produit ?", "projet_oublie"), None)
s = fil.suivi([JAPONAIS], "2026-10-15 22:00")
verifier("trois semaines apres, toujours retenu : il l'a raconte", bool(s.retenue(
    "alors, l'évaluation en japonais du 22, comment ça s'est passée ?", "en_suspens")), True)

print("Un suivi sans reponse ne clot rien")
ENTRETIEN = fait(60, "Il a un entretien pour un stage le 2026-10-05", "2026-10-05", "2026-10-04 21:00")
fil = (Fil().lui("2026-10-04 21:00", "demain j'ai un entretien pour un stage, je stresse")
       .spontane("2026-10-06 08:00", "alors, ton entretien d'hier ?", "evenement_date")
       .lui("2026-10-06 20:00", "coucou"))
s = fil.suivi([ENTRETIEN], "2026-10-06 20:00")
verifier("« coucou » douze heures apres n'est pas une reponse", s.est_clos(ENTRETIEN), False)
verifier("aucune question sur l'entretien n'est retiree", suivi.sujets_clos(fil.messages, "coucou"), ())
fil.lui("2026-10-06 20:01", "c'est le stage de l'entretien d'hier, j'ai été pris !")
s = fil.suivi([ENTRETIEN], "2026-10-06 20:05")
verifier("il en parle lui-meme : clos", s.est_clos(ENTRETIEN), True)

print("Un nouvel evenement au vocabulaire d'un ancien")
ORAL = fait(61, "Il a un oral de japonais le 2026-10-03", "2026-10-03", "2026-10-02 10:00")
fil = boucle_japonais()
fil.spontane("2026-10-01 14:46", "tu as encore en tête l'évaluation de japonais du 22 ?", "evenement_date")
fil.spontane("2026-10-01 21:52", "le japonais, c'était comment ?", "evenement_date")
fil.lui("2026-10-02 09:55", "demain j'ai un oral de japonais")
s = fil.suivi([JAPONAIS, ORAL], "2026-10-02 12:00")
verifier("les relances de la veille ne consomment pas son suivi", [f["id"] for f, _ in s.ouverts()], [61])
verifier("« bonne chance pour ton oral » passe", s.retenue("bonne chance pour ton oral de japonais demain !", "evenement_date"), None)
verifier("« et ton evaluation de japonais ? » reste retenu", bool(s.retenue("et ton évaluation de japonais, t'as eu ta note ?", "en_suspens")), True)
# Son message de 09:55 sur l'oral reste dans les trois heures : un mot commun
# avec l'evaluation (japonais) ne suffit pas a la dire « en cours ».
clos = suivi.sujets_clos(fil.messages + [{"role": "user", "content": "bon je vais réviser", "created_at": t("2026-10-02 12:00").isoformat()}], "bon je vais réviser")
verifier("l'evaluation du 22 est close", len(clos), 1)
verifier("question sur l'oral gardee", style.question_close("t'es prêt pour ton oral de japonais demain ?", clos), False)
verifier("question sur une autre evaluation gardee", style.question_close("c'est une évaluation écrite ou orale ?", clos), False)
verifier("question sur l'evaluation du 22 retiree", style.question_close("comment s'est passée ton évaluation de japonais ?", clos), True)
verifier("une affirmation n'est jamais retiree", style.question_close("je t'ai un peu harcelé avec l'évaluation de japonais.", clos), False)
verifier("un mot propre et l'issue : retiree", style.question_close("comment tu t'es sorti de l'évaluation ?", clos), True)
verifier("un mot partage avec l'oral et « passes » : gardee", style.question_close("tu passes ton oral de japonais demain ?", clos), False)

print("Deux evenements le meme jour")
COLLE = fait(45, "Il a une colle de mathématiques le 2026-10-07", "2026-10-07", "2026-09-17 21:50")
CONCERT = fait(39, "Il va voir Romsii en concert le 7 octobre à l'Élysée Montmartre", "2026-10-07", "2026-09-10 12:00")
fil = Fil().spontane("2026-10-06 18:00", "prêt pour ta colle demain ?", "evenement_date")
s = fil.suivi([COLLE, CONCERT], "2026-10-06 20:00")
verifier("la colle souhaitee, le concert reste a suivre", [f["id"] for f, _ in s.ouverts()], [39])
fil.spontane("2026-10-08 09:00", "alors, c'était comment hier ?", "evenement_date")
fil.lui("2026-10-08 09:30", "le concert de Romsii était incroyable")
s = fil.suivi([COLLE, CONCERT], "2026-10-08 10:00")
verifier("le concert raconte est clos", s.est_clos(CONCERT), True)
verifier("la colle, dont personne n'a parle, ne l'est pas", s.est_clos(COLLE), False)

print("Le rappel de la derniere conversation")
fil = boucle_japonais()
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-10-02 12:00")
ecartes = time_context._reponses_a_un_suivi(hist, t("2026-10-02 12:00"))
plainte = next(m for m in hist if m["content"].startswith("C'est la 4eme"))
verifier("« c'est la 4eme fois » n'est pas ce qu'il racontait", id(plainte) in ecartes, True)
fil = Fil().spontane("2026-10-01 21:52", "le japonais, c'était comment ?", "evenement_date")
fil.lui("2026-10-02 12:00", "j'ai trouvé un stage en alternance chez Thales, je commence lundi")
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-10-03 19:00")
verifier("une nouvelle, meme juste apres une relance, reste dans le rappel",
         time_context._reponses_a_un_suivi(hist, t("2026-10-03 19:00")), set())

print("Il est en train d'en parler")
fil = boucle_japonais()
fil.spontane("2026-10-02 18:00", "et ta note de japonais ?", "en_suspens")
hist = [dict(m) for m in fil.messages] + [{
    "role": "user", "content": "18 sur 20 !", "created_at": t("2026-10-02 18:05").isoformat(),
    "reply_to_content": "et ta note de japonais ?",
}]
fil.suivi([JAPONAIS], "2026-10-02 18:05")
verifier("il repond a une question sur le japonais : rien n'est retire", suivi.sujets_clos(hist, "18 sur 20 !"), ())

print("Le journal")
fil = (Fil().spontane("2026-10-01 10:00", "tu fais quoi ?", "silence_inhabituel")
       .spontane("2026-10-01 18:00", "t'as un moment ?", "silence_inhabituel")
       .lui("2026-10-01 20:00", "dispo maintenant"))
s = fil.suivi([], "2026-10-01 21:00")
verifier("le premier, suivi d'un autre sans qu'il reponde : sans reponse", s.a_repondu(s.envois[0]), False)
verifier("le second : il a repondu", s.a_repondu(s.envois[1]), True)

print("La memoire injectee")
faits = [JAPONAIS, ORAL, fait(62, "Il a un rendez-vous chez le dentiste le 2026-10-02", "2026-10-02")]
memory.db.get_facts = lambda active_only=True, limit=500, sujet="ewen": faits if sujet == "ewen" else []
memory.time_context._tz = lambda: TZ
memory.datetime = type("D", (datetime,), {"now": classmethod(lambda cls, tz=None: t("2026-10-02 21:00"))})
bloc = memory.bloc_faits()
verifier("celui du jour sous « Aujourd'hui »", "Aujourd'hui :\n- 2026-10-02" in bloc, True)
verifier("le passe sous son titre", "Evenements passes :\n- 2026-09-22" in bloc, True)
verifier("le tour de proactivite ne voit pas le passe", "2026-09-22" in memory.bloc_faits(evenements_passes=False), False)

print("Seconde revue")
PERMIS = fait(70, "Il a passé son permis de conduire le 2026-10-02", "2026-10-02", "2026-10-03 19:01")
fil = Fil().lui("2026-10-03 19:00", "hier j'ai passé mon permis de conduire, je l'ai eu du premier coup !")
s = fil.suivi([PERMIS], "2026-10-04 10:00")
verifier("un fait ne de son recit est clos d'emblee", s.est_clos(PERMIS), True)
verifier("... et n'est pas a suivre", s.ouverts(), [])

ROMSII = fait(38, "Il écoute les remix de Veridis avec Bushi et Romsii tous les jours")
fil = (Fil().lui("2026-10-05 20:00", "mercredi je vais voir Romsii en concert")
       .spontane("2026-10-08 08:00", "alors, c'était comment le concert de Romsii hier soir ?", "evenement_date")
       .lui("2026-10-08 09:10", "coucou"))
s = fil.suivi([ROMSII, CONCERT], "2026-10-08 09:15")
verifier("« coucou » apres le suivi ne clot pas le concert", s.est_clos(CONCERT), False)
fil.lui("2026-10-08 09:12", "tu connais le nouveau son de Romsii avec Bushi ?")
s = fil.suivi([ROMSII, CONCERT], "2026-10-08 09:15")
verifier("parler de Romsii, qu'il ecoute tous les jours, ne clot pas le concert", s.est_clos(CONCERT), False)
fil.lui("2026-10-08 09:14", "le concert était incroyable")
s = fil.suivi([ROMSII, CONCERT], "2026-10-08 09:15")
verifier("parler du concert le clot", s.est_clos(CONCERT), True)

PRODUIT = fait(12, "Il travaille sur un produit qui lui tient à cœur")
fil = (Fil().lui("2026-10-04 21:00", "demain entretien pour un stage, et mon vélo a crevé")
       .spontane("2026-10-06 09:00", "t'as réussi à réparer ton vélo ?", "en_suspens")
       .lui("2026-10-06 09:20", "oui c'est bon !"))
s = fil.suivi([ENTRETIEN, PRODUIT], "2026-10-06 10:00")
verifier("une relance sur le velo ne touche pas l'entretien", s.est_clos(ENTRETIEN), False)
verifier("... dont le suivi d'apres reste ouvert", [f["id"] for f, _ in s.ouverts()], [60])
fil.spontane("2026-10-06 11:00", "tu bosses toujours sur ton produit ?", "en_suspens").lui("2026-10-06 11:05", "ouais un peu")
s = fil.suivi([ENTRETIEN, PRODUIT], "2026-10-06 12:00")
verifier("une relance sur un autre fait non plus", s.est_clos(ENTRETIEN), False)
s = boucle_japonais().suivi([JAPONAIS], "2026-10-02 18:00")
verifier("une relance en suspens sans rapport passe", s.retenue("t'as réussi à récupérer un peu de sommeil ?", "en_suspens"), None)

PARTIEL = fait(63, "Il a un partiel d'économie le 2026-10-06", "2026-10-06", "2026-10-01 12:00")
fil = Fil().spontane("2026-10-06 08:00", "alors, c'était comment hier ?", "evenement_date")
s = fil.suivi([ENTRETIEN, PARTIEL], "2026-10-06 09:00")
verifier("un suivi sans nom, deux jours differents : le partiel reste a suivre",
         s.retenue("bonne chance pour ton partiel d'économie aujourd'hui !", "evenement_date"), None)

fil = Fil().lui("2026-10-08 08:00", "mes colles se sont bien passées, j'ai eu 15 en maths")
s = fil.suivi([COLLE], "2026-10-08 09:00")
verifier("« mes colles … maths » rejoint « colle de mathematiques »", s.est_clos(COLLE), True)
clos = ((suivi.racines(ORAL["content"]),) * 2,)
verifier("un oral de japonais a deux mots porteurs", len(clos[0][0]), 2)
verifier("« reviser du vocabulaire japonais ? » n'est pas une redemande",
         style.question_close("tu veux qu'on révise un peu de vocabulaire japonais ?", clos), False)

fil = Fil().spontane("2026-10-01 21:52", "le japonais, c'était comment ?", "evenement_date")
fil.lui("2026-10-02 12:00", "j'ai été malade toute la semaine").lui("2026-10-02 12:01", "ouais")
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-10-03 19:00")
verifier("une nouvelle courte apres une relance reste dans le rappel",
         time_context._reponses_a_un_suivi(hist, t("2026-10-03 19:00")), set())

fil = (Fil().elle("2026-10-01 21:00", "tu fais quoi ce soir ?").lui("2026-10-01 21:01", "ciné")
       .elle("2026-10-01 21:01", "tu vas voir quoi ?").lui("2026-10-01 21:02", "dune 3")
       .lui("2026-10-02 10:00", "salut"))
fil.suivi([], "2026-10-02 10:00")
rappel, ecarte = time_context._rappel([dict(m) for m in fil.messages], t("2026-10-01 21:02"), t("2026-10-02 10:00"))
verifier("des messages courts la veille ne valent pas un sujet clos", (rappel, ecarte), ("", False))

hist = [dict(m) for m in boucle_japonais().messages]
for k in range(3):
    hist.append({"role": "assistant", "content": f"relance {k} ?", "proactif": 1,
                 "created_at": t(f"2026-09-2{7 + k} 10:00").isoformat()})
hist += [{"role": "user", "content": "salut", "created_at": t("2026-10-02 09:00").isoformat()},
         {"role": "user", "content": "dsl j'avais pas le tel", "created_at": t("2026-10-02 09:00").isoformat()}]
verifier("deux messages d'affilee : les relances restent perimees", len(time_context.relances_perimees(hist)), 3)
verifier("... et la question reste permise", style.question_autorisee(hist), True)

print("Troisieme revue")
fil = (Fil().spontane("2026-09-25 20:56", "alors, l'évaluation en japonais du 22, comment ça s'est passée ?", "evenement_date")
       .lui("2026-09-26 00:26", "hey").lui("2026-09-26 00:26", "C'est la 4eme fois que tu me demande"))
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-10-02 12:00")
verifier("une reponse en deux bulles est ecartee en entier",
         len(time_context._reponses_a_un_suivi(hist, t("2026-10-02 12:00"))), 2)
hist.append({"role": "user", "content": "salut", "created_at": t("2026-10-02 12:00").isoformat()})
verifier("... le rappel est vide et dit pourquoi",
         time_context._rappel(hist, t("2026-09-26 00:26"), t("2026-10-02 12:00")), ("", True))

fil = (Fil().spontane("2026-09-23 08:15", "alors, t'as réussi hier ?", "evenement_date")
       .lui("2026-09-23 10:00", "salut").lui("2026-09-23 10:00", "ouais ça a été, j'ai eu 17"))
s = fil.suivi([JAPONAIS], "2026-09-24 10:00")
verifier("un salut puis la reponse : clos", s.est_clos(JAPONAIS), True)

fil = Fil().spontane("2026-10-06 08:00", "alors, ça a donné quoi chez Thales hier ?", "evenement_date")
s = fil.suivi([ENTRETIEN], "2026-10-06 09:00")
verifier("un suivi sans nom mais avec d'autres mots consomme le creneau", s.ouverts(), [])
fil.lui("2026-10-06 08:30", "oui je suis pris !!")
s = fil.suivi([ENTRETIEN], "2026-10-06 09:00")
verifier("... sans pouvoir clore", s.est_clos(ENTRETIEN), False)

fil = Fil().lui("2026-10-08 08:00", "mon collègue de projet m'a lâché")
s = fil.suivi([COLLE], "2026-10-08 09:00")
verifier("« collegue » ne clot pas la colle", s.est_clos(COLLE), False)

fil = (Fil().spontane("2026-10-08 08:00", "alors, ta colle de maths d'hier ?", "evenement_date")
       .lui("2026-10-08 09:30", "Hello comment tu vas ?"))
s = fil.suivi([COLLE], "2026-10-08 10:00")
verifier("« Hello comment tu vas ? » n'est pas une reponse", s.est_clos(COLLE), False)
for salut in ["Hello comment tu vas ?", "Allô ?", "Hello tu reçois bien ?", "coucou toi", "ça va ?", "salut ça va", "coucouuu"]:
    verifier(f"salut : {salut!r}", suivi.est_salutation(salut), True)
for reponse in ["oui ça va", "ouais ça a été, j'ai eu 17", "comment ça s'est passé ?"]:
    verifier(f"pas un salut : {reponse!r}", suivi.est_salutation(reponse), False)

PHYSIQUE = fait(80, "Il a une colle de physique le 2026-10-14", "2026-10-14", "2026-10-01 12:00")
GOUT = fait(23, "Il préfère l'informatique et les mathématiques à la physique")
fil = Fil().lui("2026-10-08 08:00", "ma colle de maths d'hier s'est super bien passée, 16/20")
s = fil.suivi([COLLE, PHYSIQUE, GOUT], "2026-10-08 09:00")
verifier("des colles chaque semaine : son recit clot la bonne", s.est_clos(COLLE), True)
verifier("... et pas l'autre", s.est_clos(PHYSIQUE), False)

print("Le filtre de questions ne joue qu'a la reprise")
fil = boucle_japonais()
hist = [dict(m) for m in fil.messages] + [
    {"role": "user", "content": "je regarde un anime en VO", "created_at": t("2026-10-02 18:00").isoformat()},
    {"role": "assistant", "content": "ah, lequel ?", "created_at": t("2026-10-02 18:00").isoformat()},
    {"role": "user", "content": "Frieren", "created_at": t("2026-10-02 18:05").isoformat()}]
fil.suivi([JAPONAIS], "2026-10-02 18:05")
verifier("en pleine conversation : aucun filtre", suivi.sujets_clos(hist, "Frieren"), ())
clos = ((suivi.racines(JAPONAIS["content"]),) * 2,)
verifier("« Japon » et « japonais » ne font qu'un mot",
         style.question_close("ça te donne envie d'aller au Japon, avec ton japonais ?", clos), False)
fil = (Fil().lui("2026-09-22 23:44", "bonne nuit")
       .spontane("2026-09-23 08:15", "alors, t'as réussi hier ?", "evenement_date")
       .lui("2026-09-23 10:00", "oui j'ai eu 17 !"))
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-09-23 10:00")
verifier("il vient de le raconter : elle peut rebondir dessus", suivi.sujets_clos(hist, "oui j'ai eu 17 !"), ())

print("Les relances perimees")
hist = [{"role": "assistant", "content": "alors ?", "proactif": 1, "created_at": t("2026-10-01 08:00").isoformat()},
        {"role": "user", "content": "je pense avoir bien réussi", "created_at": t("2026-10-01 20:00").isoformat()},
        {"role": "user", "content": "t'es là ?", "created_at": t("2026-10-01 23:00").isoformat()}]
verifier("un vieux message sans reponse n'est pas la rafale", time_context.relances_perimees(hist), set())
gap = time_context._gap(6 * 86400, 6, rappel=False, sujet_clos=False)
verifier("pas de « rappele plus bas » sans rappel", "rappele plus bas" in gap, False)
gap = time_context._gap(30 * 3600, 1, rappel=False, sujet_clos=False)
verifier("hier, rappel vide sans sujet clos : la consigne d'origine", "ce dont vous parliez hier" in gap, True)

print("Verification finale")
TRAVAIL = fait(10, "Il travaille beaucoup.")
ALGEBRE = fait(41, "Il travaille sur l'algèbre linéaire")
fil = (Fil().spontane("2026-10-08 08:00", "alors, ta colle de maths d'hier ?", "evenement_date")
       .lui("2026-10-08 08:30", "ça s'est bien passé, j'avais bien travaillé"))
s = fil.suivi([COLLE, TRAVAIL], "2026-10-08 09:00")
verifier("un mot generique d'un autre fait n'empeche pas la reponse", s.est_clos(COLLE), True)
fil = (Fil().spontane("2026-10-08 08:00", "alors, ta colle de maths d'hier ?", "evenement_date")
       .lui("2026-10-08 15:53", "16/20, trop content"))
s = fil.suivi([COLLE], "2026-10-08 16:00")
verifier("une reponse arrivee huit heures plus tard compte", s.est_clos(COLLE), True)
fil = (Fil().spontane("2026-10-08 08:00", "alors, ta colle de maths d'hier ?", "evenement_date")
       .lui("2026-10-08 09:00", "Hello comment tu vas ?").elle("2026-10-08 09:00", "ça va et toi ?")
       .lui("2026-10-08 09:01", "bien ! 16/20 trop content"))
s = fil.suivi([COLLE], "2026-10-08 10:00")
verifier("salut, sa reponse au salut, puis la reponse : clos", s.est_clos(COLLE), True)

fil = (Fil().lui("2026-10-08 08:00", "ma colle de maths s'est bien passée")
       .elle("2026-10-08 08:00", "tant mieux.")
       .lui("2026-10-10 18:00", "au fait ma colle, le prof a rendu les copies, finalement 17 !"))
hist = [dict(m) for m in fil.messages]
fil.suivi([COLLE, GOUT], "2026-10-10 18:00")
verifier("il reparle de sa colle : la question sur la colle reste permise",
         suivi.sujets_clos(hist, hist[-1]["content"]), ())

fil = Fil().spontane("2026-10-08 09:00", "alors, l'algèbre linéaire, ça a donné quoi hier ?", "evenement_date")
s = fil.suivi([COLLE, CONCERT, ALGEBRE], "2026-10-08 10:00")
verifier("un suivi declare qui ne nomme qu'un fait non date consomme le creneau", s.ouverts(), [])
fil = (Fil().spontane("2026-10-08 09:00", "alors, t'as réussi ?", "en_suspens")
       .lui("2026-10-08 09:20", "ouais trop bien, 16/20"))
s = fil.suivi([COLLE], "2026-10-08 10:00")
verifier("un suivi vague etiquete en suspens consomme aussi le creneau", s.ouverts(), [])
verifier("... et la redemande est retenue", bool(s.retenue("et ta colle de maths d'hier ?", "evenement_date")), True)

fil = boucle_japonais()
fil.spontane("2026-10-02 11:40", "tu fais quoi de beau ?", "silence_inhabituel")
fil.lui("2026-10-02 12:00", "salut")
hist = [dict(m) for m in fil.messages]
fil.suivi([JAPONAIS], "2026-10-02 12:00")
verifier("revenir en repondant a une relance fraiche reste une reprise",
         len(suivi.sujets_clos(hist, "salut")), 1)

print("Defauts anciens")
from datetime import timedelta, timezone  # noqa: E402

from app import llm  # noqa: E402

ici = datetime.now(timezone.utc)
iso = lambda d: d.isoformat(timespec="seconds")
hist = [{"role": "user", "content": "bonne nuit", "created_at": iso(ici - timedelta(days=6))},
        {"role": "assistant", "content": "bonne nuit.", "created_at": iso(ici - timedelta(days=6))}]
hist += [{"role": "assistant", "content": f"relance numero {k} ?", "proactif": 1,
          "created_at": iso(ici - timedelta(days=5 - k))} for k in range(4)]
hist.append({"role": "user", "content": "salut", "created_at": iso(ici)})
vus = [m["content"] for m in llm.build_messages(hist, ici - timedelta(days=2))[1:]]
verifier("ses relances perimees ne sont plus montrees, ni en clair ni en trace", vus, ["bonne nuit", "bonne nuit.", "salut"])

hist = [{"role": "user", "content": "bonne nuit", "created_at": iso(ici - timedelta(days=6))},
        {"role": "assistant", "content": "bonne nuit.", "created_at": iso(ici - timedelta(days=6))},
        {"role": "assistant", "content": "tu fais quoi de beau ?", "proactif": 1, "created_at": iso(ici - timedelta(minutes=20))},
        {"role": "user", "content": "je bosse sur mon projet", "created_at": iso(ici)}]
verifier("repondre a une relance fraiche apres six jours : l'ecart part du vrai echange",
         time_context._dernier_vrai_echange(hist, ici - timedelta(minutes=20)), ici.replace(microsecond=0) - timedelta(days=6))
verifier("... et la relance fraiche reste visible",
         "tu fais quoi de beau ?" in [m["content"] for m in llm.build_messages(hist, ici - timedelta(minutes=20))], True)

print()
print("tout passe" if not echecs else f"{echecs} echec(s)")
sys.exit(1 if echecs else 0)
