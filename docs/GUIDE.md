# IA Compagnon — Phase 1

Backend FastAPI + client de chat, avec mémoire brute en SQLite, streaming des
réponses et **synchronisation temps réel entre le PC et le mobile**.


---

## Démarrage rapide

### 1. Ollama

Ollama est installé mais le serveur doit tourner. Lance l'application Ollama
(ou `ollama serve`), puis télécharge un modèle :

```bash
ollama pull gemma3:12b
```

> Décision du projet : **un seul modèle multimodal** pour texte + vision, afin
> de ne pas faire cohabiter deux modèles dans 12 Go de VRAM. Si `gemma3:12b`
> est trop lourd au départ, `gemma3:4b` permet de tout tester, ou
> `mistral-nemo:12b` (texte seul, excellent en français). Adapte `MODEL` dans
> `.env` en conséquence.

### 2. Backend

```powershell
.\run.ps1
```

Au premier lancement : création du venv, installation des dépendances, création
du `.env` avec un `AUTH_TOKEN` généré. **Note le token affiché**, c'est lui
qu'il faudra coller dans l'interface.

### 3. Accès depuis le PC

Ouvre <http://localhost:8393>, colle le token. C'est la même interface que sur
mobile — même URL, même conversation.

---

## Accès (configuré)

**<https://mon-pc.tailnet-xxxx.ts.net>** — depuis le PC comme depuis l'iPhone.

Tailnet `tailnet-xxxx.ts.net`, machines `mon-pc` (PC) et `mon-iphone`. MagicDNS
actif, Serve activé, certificat Let's Encrypt émis et renouvelé automatiquement
par Tailscale. Le service reste **accessible uniquement depuis le tailnet** :
rien n'est exposé publiquement.

`http://localhost:8393` fonctionne aussi sur le PC.

Commandes utiles :

```bash
tailscale serve status
```

Pour tout annuler : `tailscale serve reset`.

### Secure context

Vérifié sur l'URL HTTPS : `isSecureContext`, service worker, `PushManager`,
`Notification` et `getUserMedia` sont tous disponibles. C'est ce qui débloque la
PWA installable (Phase 2), les notifications push et donc la proactivité
(Phase 3), et le micro (Phase 5).

### Pourquoi le HTTPS n'est pas optionnel

Une IP Tailscale en `http://` n'est **pas** un secure context au sens
navigateur. Conséquences directes :

- pas de service worker → **pas de PWA installable** (Phase 2)
- pas de Web Push → **pas de proactivité** (Phase 3)
- `getUserMedia()` bloqué → **pas de micro** (Phase 5)

`tailscale serve` fournit un vrai certificat Let's Encrypt et lève tout ça d'un
coup. À faire avant la Phase 2, pas après.

En attendant, `http://localhost:8393` fonctionne sur le PC (localhost est
exempté de la règle) et `http://<ip-tailscale>:8393` marche sur mobile pour
tester le chat, sans les fonctions ci-dessus.

---

## Synchronisation PC ↔ mobile

Elle repose sur deux mécanismes complémentaires :

| | Rôle |
|---|---|
| **Diffusion** (`app/hub.py`) | Chaque événement — message enregistré, fragment de génération, fin de génération — est envoyé à **toutes** les connexions actives, jamais seulement à l'émetteur. Tu écris sur le PC, ça apparaît sur le mobile pendant que ça stream. |
| **Reprise par curseur** (`db.get_after`) | Chaque message porte un `id` auto-incrémenté. À la (re)connexion, le client envoie `{"type":"sync","after_id":N}` et reçoit tout ce qu'il a manqué. |

Le second point est ce qui rend l'usage mobile viable : le réseau coupe en
permanence (changement de réseau, Doze Android), et sans reprise tu perdrais
des messages à chaque coupure. Le client reconnecte tout seul avec un backoff
exponentiel, et se resynchronise au retour de veille.

Les envois portent un `client_msg_id` : si le client rejoue un envoi après une
coupure, le serveur le reconnaît et ne le duplique pas.

**Pour vérifier :** ouvre l'app sur le PC et sur le téléphone en même temps,
envoie depuis l'un, regarde l'autre. Puis coupe le wifi du téléphone, envoie
deux messages depuis le PC, rallume le wifi — les deux messages apparaissent.

---

## Sauvegarde

La mémoire est le produit : une base perdue = amnésie totale.

```bash
python scripts/backup.py --keep 30
```

Utilise l'API de backup en ligne de SQLite, donc sûre pendant que le backend
tourne. Planifiée chaque nuit à 4 h (voir ci-dessous).

---

## Démarrage automatique

```powershell
.\scripts\installer-taches.ps1
```

Installe la tâche **« Compagnon - backend au démarrage »** : le backend se lance
à l'ouverture de session, une minute après, le temps qu'Ollama et Tailscale
soient debout. Sans console (`pythonw`), sur batterie comme sur secteur, avec
trois tentatives de redémarrage s'il meurt.

Le journal part alors dans `data/backend.log` (5 fichiers d'1 Mo en rotation) —
c'est le seul endroit où voir ce qui s'est passé, puisqu'il n'y a plus de
fenêtre.

| | |
|---|---|
| Démarrer maintenant | `Start-ScheduledTask -TaskName 'Compagnon - backend au demarrage'` |
| Arrêter | `Stop-ScheduledTask -TaskName 'Compagnon - backend au demarrage'` |
| Désinstaller | `.\scripts\installer-taches.ps1 -Desinstaller` |

`.\run.ps1` reste utilisable pour un lancement au premier plan : il arrête
l'instance de la tâche planifiée avant de démarrer, les deux ne se marchent
pas dessus.

---

## Partage du GPU

La carte n'est pas dédiée. Christina y cohabite avec les jeux, et le modèle de
langue occupe 9,2 des 12 Go. Trois mécanismes, dans `app/gpu.py` :

**Rien n'est retenu au repos.** Le backend inactif ne consomme aucune VRAM :
Ollama décharge le modèle après `KEEP_ALIVE`, et le tour de réflexion proactif
demande explicitement `keep_alive: 0` — il pense quinze secondes toutes les
demi-heures, ce n'est pas une raison pour immobiliser 9 Go en continu.

**Les modèles vocaux sont rendus.** Whisper et Kokoro tiennent ~1 Go et
restaient chargés jusqu'au redémarrage du backend dès le premier appel. Ils
sont déchargés après 15 minutes sans usage. Restent 187 Mo de contexte CUDA,
qui ne partent qu'avec le processus.

**Elle s'efface devant une autre application.** Au-delà de
`VRAM_PRESSION_MO` (4 Go) occupés par autre chose que nous, le tour de
réflexion est sauté et la VRAM est rendue sans attendre l'expiration du
`keep_alive`. Un bureau chargé tient dans 2 Go, un jeu en prend 4 à 8 : la
séparation est nette. Une conversation en cours (moins de 5 minutes) ou un
appel en cours ne sont jamais interrompus par ce mécanisme.

Windows ne rapporte pas la VRAM par processus (`nvidia-smi` renvoie `[N/A]`) :
la mesure se fait par soustraction, total occupé moins ce qu'Ollama déclare
tenir, moins nos modèles vocaux.

L'état est visible dans `GET /api/health`, champ `gpu`.

Le déclenchement manuel (`POST /api/proactive/run`) passe outre : c'est une
demande explicite.

---

## Notifications

**Un seul appareil qui regarde annule tout envoi.** Pas seulement celui-là :
tous. Si l'utilisateur répond depuis son téléphone, il a lu le message à la seconde où
il est arrivé — le faire sonner sur le PC n'a plus d'objet.

Le critère est la **visibilité de la page**, pas la connexion. Un onglet oublié
sur le PC verrouillé reste connecté des heures et bâillonnerait toute la
proactivité. Le client annonce sa visibilité à l'ouverture du WebSocket puis à
chaque `visibilitychange`.

Le service worker refait le test sur `visibilityState`, pour le cas où le
WebSocket serait tombé alors que l'app est visible. Il ne teste **pas**
`Client.focused` : dans une PWA iOS, cette propriété vaut régulièrement `false`
alors que l'app est bien au premier plan.

Trancher côté serveur vaut mieux que côté client : ne rien envoyer est plus sûr
que recevoir puis taire, un push reçu et non affiché comptant comme une
violation de `userVisibleOnly`.

`POST /api/push/test` passe outre (`forcer=true`), sans quoi il ne testerait
rien depuis l'appareil qu'on regarde.

---

## L'heure des messages

Chaque bulle porte son heure d'envoi, flottante en bas à droite : elle se loge
au bout de la dernière ligne quand il reste la place, et passe seule à la ligne
sinon. Au survol, la date complète — l'heure seule devient ambiguë dès qu'on
remonte de quelques jours.

Deux pièges, tous deux évités :

**Le fuseau.** Les horodatages sont stockés en UTC avec leur décalage
(`2026-09-11T07:21:56+00:00`). Un horodatage sans décalage serait lu comme une
heure *locale* par le navigateur, soit deux heures d'erreur en été, sans le
moindre signe. `dateDe()` force l'UTC quand la marque manque.

**Le flux de génération.** La réponse arrive par fragments, et le code faisait
`el.textContent += fragment` — ce qui aurait effacé l'heure à chaque morceau.
Le texte vit donc dans son propre `.msg-texte`, et l'heure à côté.

La bulle optimiste affiche l'heure de l'appareil ; elle est remplacée par celle
du serveur dès la confirmation, qui fait foi pour le PC comme pour le mobile.

---

## Plusieurs messages d'affilée

Christina attend **2,5 s** après chaque message de l'utilisateur avant de répondre, et
tant qu'il tape (le client envoie un signal de frappe, au plus toutes les 1,5 s).
Deux messages envoyés à la suite reçoivent donc une seule réponse, qui les a lus
tous les deux.

Si un nouveau message arrive pendant qu'elle écrit, la réponse en cours est
jetée — base et écrans — et refaite avec tout ce qu'il a envoyé. Une réponse
déjà livrée n'est jamais retirée.

Réglages : `REPONSE_ATTENTE_S`, `REPONSE_FRAPPE_S`, `REPONSE_ATTENTE_MAX_S`
(au-delà de 60 s de frappe, elle répond quand même).

## Répondre à un message

Glisser une bulle vers la droite (téléphone) ou double-cliquer (PC), comme sur
une messagerie. La citation apparaît dans la bulle ; un tap dessus ramène au
message d'origine. Côté modèle, le message de l'utilisateur arrive précédé de
`[Il répond à ton message : « … »]`, sans quoi une réponse à un message ancien
tomberait hors contexte. Colonne `reply_to` de la table `messages`.

## Séparateurs de jour

Un séparateur « Aujourd'hui », « Hier », le jour de la semaine ou la date marque
chaque changement de jour, collé en haut du fil pendant le défilement.

---

## Apparence

**L'app s'appelle Amadeus, l'agent s'appelle Christina.** Le nom sur l'écran
d'accueil, le titre de l'onglet et l'écran de connexion disent Amadeus ; la
barre de conversation et la persona disent Christina. Les deux ne changent pas
au même endroit : le premier vit dans `web/manifest.json` et `index.html`, la
seconde dans `persona/`.

### Icônes

```bash
python scripts/make_icons.py
```

Régénère les quatre PNG depuis `Icone/logo.png`. Le logo est décodé et réécrit
à la main, sans Pillow — le script écrivait déjà des PNG de cette façon, le
décodage en est le miroir, et l'opération ne se fait qu'au moment où l'on
change de logo.

**Deux tailles de logo, parce que les deux usages diffèrent.** Une icône
ordinaire est affichée telle quelle et le logo occupe 86 % du côté. Une icône
*maskable* est rognée par le système, au pire par un cercle de 80 % de
diamètre : pour un logo large de 1,46 fois sa hauteur, la demi-diagonale vaut
0,61 fois sa largeur, il faut donc l'inscrire dans 65 % du côté pour qu'aucun
angle ne soit amputé. D'où `icon-512-maskable.png`, déclaré séparément dans le
manifeste.

Contraintes sur le fichier source : PNG **8 bits par canal, non entrelacé**
(le script le dit clairement sinon). RGB, RGBA, gris et palette sont gérés.
Au moins 512 px sur le plus grand côté, sinon l'icône 512 est un
agrandissement.

**iOS ne remplace pas l'icône d'une PWA déjà installée** : il faut supprimer le
raccourci de l'écran d'accueil et le réajouter depuis Safari.

### Thèmes

Six palettes, au choix dans **Mémoire → Apparence** : Nuit (par défaut),
Ardoise (l'ancienne), Encre (noir profond, pour les écrans OLED), Forêt, Aube
et Clair. Plus une entrée **Auto**, qui suit le réglage clair/sombre du
téléphone et bascule sans recharger.

Tout tient dans `web/themes.css` : une seule liste de variables, six valeurs
possibles, posées sur `<html data-theme="...">`. **Aucune couleur en dur
ailleurs** — une couleur écrite directement dans `style.css` survivrait au
changement de thème, ce qui est le seul vrai piège de ce système. Les fonds de
champ, les surimpressions et le texte posé sur l'accent ont donc chacun leur
variable.

Le thème est appliqué par un script en ligne dans le `<head>`, avant le premier
rendu : sinon l'app s'affiche une fraction de seconde dans la palette par
défaut avant de basculer.

`theme-color` est mis à jour en même temps, sinon la barre d'état d'iOS reste
sur la couleur du thème précédent et la PWA se retrouve avec un bandeau
dépareillé.

---

## Installer sur l'iPhone

Ouvre <https://mon-pc.tailnet-xxxx.ts.net> dans **Safari** (pas Chrome : sur
iOS seul Safari peut installer une PWA), puis **Partager** → **Sur l'écran
d'accueil**. Un bandeau dans l'app rappelle le geste.

Une fois installée, l'app s'ouvre en plein écran, sans barre d'adresse, avec sa
propre icône. C'est aussi la **condition des notifications push sur iOS** — donc
de toute la proactivité prévue en Phase 3.

Le service worker est délibérément **network-first** : il ne sert le cache qu'en
repli hors ligne. Une correction du CSS ou du JS arrive donc immédiatement, sans
risque de rester bloqué sur une version périmée — ce qui est particulièrement
pénible à rattraper sur iOS.

### Hors ligne

Quand le PC est éteint ou le réseau coupé, la coquille de l'app se charge quand
même. Un message écrit dans cet état n'est pas refusé : il est accepté, gardé en
local et **rejoué automatiquement à la reconnexion**. Le compteur « en attente »
dans la barre du haut indique ce qui n'est pas encore parti. Le serveur
déduplique sur `client_msg_id`, donc rien ne part en double.

## Christina — mémoire, proactivité, notifications

### Activer les notifications

Ouvre le panneau **** dans l'app, puis **Activer les notifications**. Sur
iPhone ça n'est possible que depuis la PWA installée sur l'écran d'accueil.
Le bouton **Tester** envoie une notification immédiate pour vérifier.

Sans notifications, la proactivité ne sert à rien : le WebSocket ne porte que
la conversation active, il n'atteint pas un téléphone dont l'app est fermée.

### Ce qu'elle sait de toi

Le même panneau liste les faits appris, avec leur type et leur date pour les
événements. Chaque fait peut être **corrigé** () ou **oublié** (×) — une
intervention manuelle le verrouille, l'extraction automatique n'y reviendra
plus.

L'extraction tourne **après** chaque réponse, jamais avant : la conversation
n'attend jamais après elle.

### Proactivité

Un tour de réflexion s'exécute toutes les 30 minutes. La plupart du temps il se
conclut par un silence — c'est voulu, le biais naturel d'un modèle est de
toujours trouver quelque chose à dire.

Garde-fous, vérifiés **avant** toute génération :

| Règle | Valeur |
|---|---|
| Plafond journalier | 5 messages spontanés |
| Conversation en cours | pas d'envoi si un message date de moins de 45 min |
| Backoff | 6 h après un message sans réponse, silence total après 2 |
| Heures de silence | désactivées (`PROACTIF_SILENCE_DEBUT/FIN` dans `.env`) |

Puis, une fois le message proposé, deux garde-fous durs, indépendants du
modèle : une formulation trop proche d'un de ses derniers messages, et un
**sujet déjà suivi** (`app/suivi.py`) :

- un événement daté se suit une fois la veille ou le jour même, une fois dans
  les trois jours après, et plus du tout une fois que l'utilisateur l'a raconté ;
- un autre sujet de sa mémoire revient au plus une fois par semaine.

Quand il revient après une absence, une question sur un événement déjà
raconté est retirée de sa première réponse, sauf s'il est justement en train
d'en parler. Elle s'en souvient, et peut en parler ; elle ne redemande pas
comment ça s'est passé. Cas vérifiés : `python scripts/verifier_suivi.py`.

Le panneau  affiche le journal complet, **silences compris avec leur raison**.
C'est le seul moyen de régler le comportement au lieu de le deviner.

Pour déclencher un tour à la demande :

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" "http://localhost:8393/api/proactive/run?forcer=true"
```

### Photos et vidéos

Le bouton **+** dans la barre de saisie ouvre la photothèque ou l'appareil
photo. Les images sont redimensionnées à 1280 px et réencodées en JPEG **avant**
l'envoi — ça allège la liaison Tailscale, accélère l'analyse, et règle au
passage le HEIC des photos iPhone.

Le modèle conversationnel est texte seul. Une photo est donc décrite **une
seule fois, à l'envoi**, par `qwen2.5vl:7b`, et cette description est conservée.
Christina discute ensuite depuis ce texte.

Ce choix évite de faire cohabiter deux modèles en VRAM, ce qui imposerait un
rechargement de 10 à 20 secondes à chaque bascule. Il a un second avantage :
l'historique reste du texte, donc une photo envoyée aujourd'hui reste évocable
dans six mois sans relancer la vision. Contrepartie assumée : Christina lit une
description, elle ne voit pas les pixels.

Compter une trentaine de secondes pour la première photo (chargement du modèle
vision en VRAM), moins ensuite.

#### Vidéos — ffmpeg requis

Le code est écrit mais **n'a jamais été exécuté** : ffmpeg n'est pas installé.

```bash
winget install Gyan.FFmpeg
```

Rouvre un terminal et relance le backend. Sans ffmpeg, l'envoi d'une vidéo est
refusé avec un message explicite ; les photos ne sont pas concernées.

L'extraction prend six images réparties uniformément sur la durée — volontairement
simple, la détection de scènes n'apporterait pas grand-chose sur une vidéo
personnelle de quelques dizaines de secondes.

### Appel vocal : configuration GPU

La synthèse tourne sur GPU. Cela suppose deux réglages, faits une fois.

**Côté Ollama**, deux variables d'environnement **utilisateur** :

| Variable | Valeur |
|---|---|
| `OLLAMA_FLASH_ATTENTION` | `1` |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` |

Elles quantifient le cache du modèle et libèrent ~560 Mo de VRAM — exactement
ce qu'il faut pour loger Kokoro à côté du LLM et de Whisper. Sans elles, le
débit du LLM s'effondre de 35 à 0,8 token par seconde.

Attention : elles s'appliquent à **tous** tes projets Ollama. Pour revenir en
arrière :

```bash
setx OLLAMA_KV_CACHE_TYPE ""
```

Puis redémarre Ollama. Et **redémarre-le depuis un terminal ouvert après** avoir
défini les variables : un terminal plus ancien transmet un environnement figé.

**Côté Python**, `onnxruntime-gpu` remplace `onnxruntime`. `run.ps1` s'en
charge, y compris du retrait du doublon que `kokoro-onnx` réinstalle.

Pour revenir à la synthèse sur processeur sans rien désinstaller :
`KOKORO_GPU=0` dans `.env`.

**En cas de lenteur inexpliquée**, vérifier d'abord les orphelins : arrêter
Ollama ne tue pas toujours ses `llama-server`, qui gardent la VRAM.

```bash
nvidia-smi
```

### Le post-traitement des questions finales

La persona demande qu'au plus un message sur trois se termine par une question.
Quatre versions successives n'ont pas suffi : le modèle comprend la règle mais
ne la tient pas — 66 % mesurés sur une conversation réelle.

[app/style.py](../app/style.py) l'applique donc après coup, où c'est déterministe :
une question finale est interdite dès que l'une des **deux dernières** réponses
en contenait déjà une. Cela produit le rythme question / pas de question / pas
de question, soit exactement la cible.

Trois précautions dans l'implémentation :

- **La décision est prise avant la génération.** Si une question est autorisée,
  le flux passe tel quel, sans retenue. Ce n'est que dans le cas contraire qu'on
  retient la phrase en cours, pour qu'une question ne clignote jamais à l'écran.
- **Un message qui n'est *qu'*une question reste intact.** Le tronquer ne
  laisserait rien, et une question seule est souvent la bonne réponse — c'est
  d'ailleurs ce qu'on attend après un silence de plusieurs jours.
- **Les emojis de fin sont ignorés** pour détecter la ponctuation réelle. Sans
  ça, « t'étais passé où ?  » n'était pas vu comme une question.

Les messages spontanés ne passent pas par là : leur nature est justement
d'ouvrir sur une question.

Pour désactiver : `POST_TRAITEMENT_QUESTIONS=0` dans `.env`.

### Régler la persona

Ce dépôt fournit `persona/v1.md`, un exemple ; la persona réelle n'est pas
publiée. On n'édite **jamais** une version en place : on crée `v2.md`, que le
backend charge automatiquement. Chaque message reste étiqueté avec la version
qui l'a produit.

Pour mesurer l'effet d'un changement plutôt que de l'estimer (script de mesure
non inclus dans ce dépôt) :

```bash
python scripts/scenarios.py -n 4
```

Sept situations types (quotidien banal, désaccord, reprise après trois jours,
sujet creusé, mauvaise nouvelle, question piège, photo envoyée) et un décompte
des anti-patterns. Passe plusieurs modèles en arguments pour les comparer, et
`PERSONA_VERSION=v6` en variable d'environnement pour comparer deux personas.

**Toujours utiliser `-n` avec au moins 4 tirages.** La génération tourne à
température 0,8 : sur un seul tirage le bruit dépasse largement l'effet d'un
changement de persona, et on conclut n'importe quoi. Les premières mesures du
projet ont été faites sur un tirage unique et ne sont pas fiables.

### Tester sans polluer la vraie conversation

```powershell
.\run.ps1 -Test
```

Bac à sable sur <http://localhost:8394> : base `data/test-compagnon.db` vide,
**proactivité et notifications coupées**, production intacte sur 8393. Les deux
tournent en même temps.

C'est né d'un vrai dégât : des messages de développement mêlés à la
conversation réelle, et **les six faits que Christina connaissait de l'utilisateur
venaient tous de mes tests** — un projet de trading algo, un entretien
d'embauche. Elle les réinjectait dans chaque échange, et le symptôme n'est
apparu que des jours plus tard.

Même raison pour `POST /api/proactive/run`, qui **simule par défaut** : il rend
la décision et le message qu'elle aurait envoyé, sans rien écrire ni notifier.
Il faut `?envoyer=true` pour qu'elle parle vraiment. Une route de diagnostic
capable d'écrire dans la conversation n'est pas un outil de diagnostic — la
leçon a coûté un message parasite.

`scripts/scenarios.py` ne touche pas au journal : il lit la persona et les
faits, et n'écrit jamais de message.

## Structure

```
app/
  main.py          routes HTTP + WebSocket, orchestration de la génération
  db.py            SQLite — source de vérité, log brut immuable
  hub.py           diffusion multi-appareils, sérialisation des générations
  llm.py           client Ollama en streaming
  persona.py       chargement de la persona versionnée
  time_context.py  conscience du temps injectée à chaque tour
  auth.py          bearer token
  config.py        lecture du .env
  gpu.py           veilleur VRAM : rendre la carte quand une autre appli la prend
persona/
  v1.md            persona de départ — à retravailler en Phase 3
web/
  index.html       client de chat (PC + mobile)
  themes.css       les six palettes, une seule liste de variables
  app.js           WebSocket, synchro, file d'attente d'envoi, themes, installation
  sw.js            service worker network-first (servi depuis / pour la portee)
  manifest.json    PWA : standalone, icones, couleurs
  icons/           192, 512 (dont maskable) et apple-touch-icon 180
Icone/
  logo.png              source des icones de la PWA (RGBA 490x336)
scripts/
  backup.py
  installer-taches.ps1  taches planifiees : backend au demarrage, sauvegarde 4 h
  make_icons.py    regenere les icones (PNG ecrits sans dependance)
```

### Sur la persona

La persona est le **chantier principal** du projet, pas un réglage : on crée
`v2.md`, `v3.md`… sans jamais éditer une version existante en place. Huit
versions à ce jour ; le journal de ce qu'a donné chacune est dans
Chaque message assistant est stocké avec la version de persona qui l'a produit
(colonne `persona_version`), ce qui permet de corréler après coup un changement
de comportement avec un changement de prompt — et de revenir en arrière.

Le contexte temporel (`time_context.py`) est déjà injecté à chaque tour : date,
heure, moment de la journée et surtout écart depuis le dernier message, avec la
règle dure « ne jamais faire semblant de savoir ce qui s'est passé pendant un
silence ».

---

## État de la Phase 1 — terminée

- [x] API FastAPI de base
- [x] Connexion à Ollama + streaming des tokens
- [x] SQLite : log brut de tous les messages (source de vérité)
- [x] WebSocket avec IDs de message
- [x] Diffusion multi-appareils + reprise par curseur + anti-doublon
- [x] Bearer token
- [x] Client web utilisable sur PC et mobile
- [x] Tailscale entre PC et mobile
- [x] `tailscale serve` → HTTPS, secure context vérifié
- [x] Sauvegarde nocturne planifiée (4h, 30 archives)

Testé de bout en bout : rejet d'un mauvais token, diffusion live entre deux
appareils, reprise après coupure réseau, anti-doublon sur renvoi, et WebSocket
en `wss://` à travers le proxy Tailscale.

## API

| Route | Auth | Rôle |
|---|---|---|
| `GET /` | — | Client de chat |
| `GET /api/ping` | — | Le backend répond-il |
| `GET /api/health` | Bearer | État d'Ollama, modèle, persona, nb de messages |
| `GET /api/history?after_id=N` | Bearer | Historique (N=0 → 200 derniers) |
| `WS /ws` | 1re trame | Chat temps réel |
