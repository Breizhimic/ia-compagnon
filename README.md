# IA Compagnon

Application de discussion avec une IA qui tourne entièrement sur le PC, avec
une mémoire de long terme et un accès depuis le téléphone, comme une
messagerie. La conversation est synchronisée en temps réel entre le PC et le
mobile.

<img src="docs/apercu.png" alt="Conversation sur téléphone, avec la persona d'exemple" width="360">

## Fonctionnalités

- Réponses en streaming, synchronisées entre tous les appareils ouverts.
- Mémoire : ce que l'IA apprend sur l'utilisateur est stocké séparément de ses
  propres goûts, et réutilisé dans les conversations suivantes.
- Proactivité : l'IA peut relancer la conversation, avec notifications push.
- Photos et vidéos : description par un modèle de vision local.
- Appel vocal : transcription (faster-whisper) et voix (Kokoro) sur GPU.
- Persona versionnée : chaque message est enregistré avec la version du prompt
  qui l'a produit, pour relier un changement de comportement à un changement de prompt.
- Application installable sur iPhone (PWA), thèmes, fonctionnement hors ligne.

![Mémoire : ce que l'IA a retenu de l'utilisateur, séparé de ses propres goûts](docs/memoire.png)

## Architecture

```
téléphone / PC (PWA) ◄── WebSocket, HTTPS via Tailscale ──► FastAPI
                                                            │
                         SQLite (messages, mémoire) ◄───────┤
                         Ollama (texte + vision) ◄──────────┤
                         faster-whisper + Kokoro (voix) ◄───┘
```

- Un seul modèle multimodal pour le texte et la vision, pour ne pas faire
  cohabiter deux modèles dans 12 Go de mémoire graphique.
- Le service s'efface quand une autre application a besoin du GPU.
- Accès protégé par jeton, uniquement à l'intérieur du réseau Tailscale, en
  HTTPS (indispensable pour le micro et les notifications sur iOS).

## Stack

Python, FastAPI, WebSocket, SQLite, Ollama, faster-whisper, Kokoro (ONNX),
Web Push, HTML/CSS/JS sans framework.

## Installation

```powershell
ollama pull gemma3:12b
.\run.ps1
```

Au premier lancement, `run.ps1` crée l'environnement Python, installe les
dépendances et génère un `.env` avec un jeton d'accès. L'interface est ensuite
sur http://localhost:8393.

La persona fournie (`persona/v1.md`) est un exemple : la version réelle n'est
pas publiée.

## Documentation

[docs/GUIDE.md](docs/GUIDE.md) : accès mobile, synchronisation, partage du GPU,
notifications, réglage de la persona, API.
