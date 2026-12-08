/* Client de chat — PC et mobile.
 *
 * Deux mecanismes rendent la conversation identique sur tous les appareils :
 *   1. le serveur diffuse chaque evenement a toutes les connexions actives ;
 *   2. a chaque (re)connexion, le client demande "tout ce qui a un id > N".
 * Le reseau mobile coupe en permanence : la reconnexion automatique avec
 * backoff n'est pas un bonus, c'est la condition pour que ce soit utilisable.
 */

const TOKEN_KEY = "compagnon_token";
const CLIENT_KEY = "compagnon_client_id";
const OUTBOX_KEY = "compagnon_outbox";
const HINT_KEY = "compagnon_hint_vu";

const gate = document.getElementById("gate");
const gateForm = document.getElementById("gate-form");
const gateError = document.getElementById("gate-error");
const tokenInput = document.getElementById("token-input");
const appEl = document.getElementById("app");
const thread = document.getElementById("thread");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const dot = document.getElementById("dot");
const statusText = document.getElementById("status-text");

let ws = null;
let token = localStorage.getItem(TOKEN_KEY) || "";
let lastId = 0;          // curseur de synchronisation
let backoff = 1000;
let authed = false;
let keepAlive = null;
const streaming = new Map();   // id -> element en cours de generation

/* File d'attente d'envoi.
 *
 * Sur mobile la connexion tombe en permanence. Bloquer la saisie a chaque
 * coupure rendrait l'app penible ; on accepte donc le message tout de suite,
 * on le garde en local, et on le rejoue a la reconnexion. Le serveur
 * deduplique sur client_msg_id, donc rejouer est sans danger : on ne retire
 * un message de la file que lorsque le serveur confirme l'avoir enregistre. */
let outbox = [];
try {
  outbox = JSON.parse(localStorage.getItem(OUTBOX_KEY) || "[]");
} catch { outbox = []; }

function persistOutbox() {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox)); } catch {}
}

function enfiler(item) {
  outbox.push(item);
  persistOutbox();
  rafraichirStatut();
}

function retirerDeLaFile(clientMsgId) {
  const avant = outbox.length;
  outbox = outbox.filter((m) => m.client_msg_id !== clientMsgId);
  if (outbox.length !== avant) {
    persistOutbox();
    rafraichirStatut();
  }
}

function viderLaFile() {
  if (!authed || !ws || ws.readyState !== WebSocket.OPEN) return;
  for (const item of outbox) {
    ws.send(JSON.stringify({
      type: "user_message",
      content: item.content,
      client_msg_id: item.client_msg_id,
      client_id: clientId,
      reply_to: item.reply_to || null,
    }));
  }
}

// crypto.randomUUID n'existe pas hors secure context (http:// sur IP Tailscale).
function uuid() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

let clientId = localStorage.getItem(CLIENT_KEY);
if (!clientId) {
  clientId = uuid();
  localStorage.setItem(CLIENT_KEY, clientId);
}

/* ---------- rendu ---------- */

function atBottom() {
  return thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
}

function scroll(force) {
  if (force || atBottom()) thread.scrollTop = thread.scrollHeight;
}

function elementMedia(kind, src) {
  const el = document.createElement(kind === "video" ? "video" : "img");
  el.className = "msg-media";
  el.src = src;
  if (kind === "video") el.controls = true;
  return el;
}

// Les medias sont derriere le token : on ne peut pas les mettre dans un src
// directement, il faut les recuperer avec l'en-tete d'autorisation.
async function chargerMedia(placeholder, mediaId, kind) {
  try {
    const r = await fetch(`/api/media/${mediaId}`, {
      headers: { Authorization: "Bearer " + token },
    });
    if (!r.ok) throw new Error();
    const el = elementMedia(kind, URL.createObjectURL(await r.blob()));
    el.addEventListener("load", () => scroll(false), { once: true });
    placeholder.replaceWith(el);
  } catch {
    placeholder.textContent = "média indisponible";
  }
}

/* ---------- heure d'envoi ---------- */

function dateDe(iso) {
  if (!iso) return new Date();
  // Les horodatages du serveur portent leur fuseau (« +00:00 »). Si jamais
  // l'un n'en avait pas, le navigateur le lirait comme une heure LOCALE : deux
  // heures d'ecart en ete, silencieusement. On force l'UTC dans ce cas.
  const brut = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + "Z";
  const d = new Date(brut);
  return isNaN(d) ? new Date() : d;
}

function elementHeure(iso) {
  const d = dateDe(iso);
  const el = document.createElement("span");
  el.className = "heure";
  el.textContent = d.toLocaleTimeString("fr-FR", {
    hour: "2-digit",
    minute: "2-digit",
  });
  // Au survol, la date complete : l'heure seule devient ambigue des qu'on
  // remonte la conversation de quelques jours.
  el.title = d.toLocaleString("fr-FR", {
    weekday: "long", day: "numeric", month: "long",
    hour: "2-digit", minute: "2-digit",
  });
  if (iso) el.dataset.iso = iso;
  return el;
}

// Seules les bulles de conversation portent une heure : ni les avis, ni les
// erreurs, qui ne sont pas des messages.
const AVEC_HEURE = new Set(["user", "assistant"]);

/* ---------- separateurs de jour ---------- */
// L'heure seule ne suffisait pas : quand tous les messages tombent vers 23 h,
// rien ne dit s'ils datent d'hier ou de la semaine derniere. Comme sur une
// messagerie, un separateur marque chaque changement de jour.

function cleJour(d) {
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

function libelleJour(d) {
  const auj = new Date();
  const minuit = new Date(auj.getFullYear(), auj.getMonth(), auj.getDate());
  const jour = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const ecart = Math.round((minuit - jour) / 86400000);
  if (ecart === 0) return "Aujourd'hui";
  if (ecart === 1) return "Hier";
  if (ecart > 1 && ecart < 7) {
    const j = d.toLocaleDateString("fr-FR", { weekday: "long" });
    return j.charAt(0).toUpperCase() + j.slice(1);
  }
  const opts = { weekday: "short", day: "numeric", month: "long" };
  if (d.getFullYear() !== auj.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString("fr-FR", opts);
}

function separerJour(d) {
  const dates = thread.querySelectorAll("[data-jour]");
  const dernier = dates.length ? dates[dates.length - 1].dataset.jour : null;
  const cle = cleJour(d);
  if (dernier === cle) return cle;
  const sep = document.createElement("div");
  sep.className = "jour";
  sep.dataset.date = d.toISOString();
  sep.textContent = libelleJour(d);
  thread.appendChild(sep);
  return cle;
}

// « Aujourd'hui » devient « Hier » a minuit : on relit les libelles quand
// l'app revient au premier plan.
function relibellerJours() {
  thread.querySelectorAll(".jour").forEach((sep) => {
    sep.textContent = libelleJour(new Date(sep.dataset.date));
  });
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") relibellerJours();
});

/* ---------- citation ---------- */

function elementCitation(id, role, texte) {
  const c = document.createElement("div");
  c.className = "citation";
  const qui = document.createElement("span");
  qui.className = "citation-qui";
  qui.textContent = role === "assistant" ? "Christina" : "Toi";
  const t = document.createElement("span");
  t.className = "citation-texte";
  t.textContent = texte || "…";
  c.append(qui, t);
  c.addEventListener("click", (e) => {
    e.stopPropagation();
    const cible = thread.querySelector(`[data-id="${id}"]`);
    if (!cible) return;
    cible.scrollIntoView({ block: "center", behavior: "smooth" });
    cible.classList.remove("flash");
    void cible.offsetWidth;
    cible.classList.add("flash");
  });
  return c;
}

function bubble(role, text, opts = {}) {
  const stick = atBottom();
  const el = document.createElement("div");
  el.className = "msg " + role + (opts.pending ? " pending" : "");
  if (opts.id) el.dataset.id = opts.id;
  if (opts.clientMsgId) el.dataset.clientMsgId = opts.clientMsgId;
  if (AVEC_HEURE.has(role)) {
    el.dataset.jour = separerJour(dateDe(opts.createdAt));
  }
  if (opts.replyTo) {
    el.appendChild(elementCitation(opts.replyTo, opts.replyToRole, opts.replyToContent));
  }

  if (opts.mediaUrl || opts.mediaId) {
    el.classList.add("avec-media");
    if (opts.mediaUrl) {
      // Aperçu local déjà en mémoire : pas de re-téléchargement.
      el.appendChild(elementMedia(opts.mediaKind, opts.mediaUrl));
    } else {
      const attente = document.createElement("div");
      attente.className = "media-attente";
      attente.textContent = opts.mediaKind === "video" ? "vidéo…" : "photo…";
      el.appendChild(attente);
      chargerMedia(attente, opts.mediaId, opts.mediaKind);
    }
    const t = document.createElement("div");
    t.className = "msg-texte";
    t.textContent = text || "";
    if (!text) t.hidden = true;
    el.appendChild(t);
  } else if (AVEC_HEURE.has(role)) {
    // Le texte vit dans son propre element : le flux de generation ecrit
    // dedans, sans quoi chaque fragment recu effacerait l'heure.
    const t = document.createElement("span");
    t.className = "msg-texte";
    t.textContent = text;
    el.appendChild(t);
  } else {
    el.textContent = text;
  }

  if (AVEC_HEURE.has(role)) {
    el.appendChild(elementHeure(opts.createdAt));
  }

  // Messages consecutifs du meme auteur : on les rapproche et on redresse le
  // coin qui les relie. Sur un ecran de telephone, une reponse decoupee en
  // trois bulles espacees prend le tiers de la hauteur pour trois lignes.
  const precedent = thread.lastElementChild;
  if (
    (role === "user" || role === "assistant") &&
    precedent &&
    precedent.classList.contains(role)
  ) {
    el.classList.add("suite");
  }

  thread.appendChild(el);
  scroll(stick);
  return el;
}

function notice(text) {
  bubble("notice", text);
}

function renderMessage(m) {
  if (m.id && thread.querySelector(`[data-id="${m.id}"]`)) return;

  // Message parti de cet appareil : on a deja affiche la bulle en optimiste.
  if (m.client_msg_id) {
    // Le serveur confirme l'enregistrement : on peut lacher la file d'attente.
    retirerDeLaFile(m.client_msg_id);
    const existing = thread.querySelector(`[data-client-msg-id="${m.client_msg_id}"]`);
    if (existing) {
      existing.classList.remove("pending");
      existing.dataset.id = m.id;
      // La bulle optimiste affichait l'heure de cet appareil ; on la remplace
      // par celle du serveur, qui fait foi pour les deux appareils.
      const h = existing.querySelector(".heure");
      if (h && m.created_at) h.replaceWith(elementHeure(m.created_at));
      if (m.id > lastId) lastId = m.id;
      return;
    }
  }

  bubble(m.role, m.content, {
    id: m.id,
    clientMsgId: m.client_msg_id,
    mediaId: m.media_id,
    mediaKind: m.media_kind,
    createdAt: m.created_at,
    replyTo: m.reply_to,
    replyToContent: m.reply_to_content,
    replyToRole: m.reply_to_role,
  });
  if (m.id > lastId) lastId = m.id;
}

let texteEnLigne = "en ligne";
let dernierStatut = { state: "", text: "connexion…" };

function setStatus(state, text) {
  dernierStatut = { state, text };
  dot.className = "dot " + state;
  const enAttente = outbox.length;
  statusText.textContent =
    enAttente > 0 ? `${text} · ${enAttente} en attente` : text;
  // La saisie reste toujours active : hors ligne, le message part dans la
  // file d'attente au lieu d'etre refuse.
}

// Le compteur "en attente" fait partie du statut : il faut le redessiner
// quand la file bouge, sinon il reste fige sur une valeur perimee.
function rafraichirStatut() {
  setStatus(dernierStatut.state, dernierStatut.text);
}

/* ---------- websocket ---------- */

function wsUrl() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws`;
}

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;

  setStatus("", "connexion…");
  ws = new WebSocket(wsUrl());

  ws.onopen = () => {
    authed = false;
    ws.send(
      JSON.stringify({
        type: "auth",
        token,
        client_id: clientId,
        // Le serveur n'envoie aucune notification tant qu'un appareil regarde.
        // La connexion seule ne suffirait pas a le lui dire : un onglet
        // oublie sur le PC verrouille reste connecte des heures.
        visible: document.visibilityState === "visible",
      })
    );
  };

  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }

    switch (msg.type) {
      case "ready": {
        authed = true;
        backoff = 1000;
        texteEnLigne = msg.persona_version ? `en ligne · ${msg.persona_version}` : "en ligne";
        setStatus("on", texteEnLigne);
        // Reprise : tout ce qui est arrive pendant qu'on etait absent,
        // y compris ce qui a ete envoye depuis l'autre appareil.
        ws.send(JSON.stringify({ type: "sync", after_id: lastId }));
        // Puis on rejoue ce qui n'a pas pu partir.
        viderLaFile();
        clearInterval(keepAlive);
        keepAlive = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "ping" }));
          }
        }, 25000);
        break;
      }

      case "backlog":
        msg.messages.forEach(renderMessage);
        scroll(true);
        break;

      case "message":
        renderMessage(msg.message);
        break;

      case "analyse":
        // Le modele vision tourne : ca peut prendre un moment, surtout au
        // premier media (chargement du modele en VRAM).
        setStatus("on", "elle regarde…");
        break;

      case "generating": {
        setStatus("on", texteEnLigne);
        const el = bubble("assistant", "", { id: msg.id });
        el.classList.add("cursor");
        streaming.set(msg.id, el);
        break;
      }

      case "delta": {
        let el = streaming.get(msg.id);
        if (!el) {
          el = bubble("assistant", "", { id: msg.id });
          el.classList.add("cursor");
          streaming.set(msg.id, el);
        }
        const stick = atBottom();
        const t = el.querySelector(".msg-texte");
        if (t) t.textContent += msg.chunk;
        else el.textContent += msg.chunk;
        scroll(stick);
        break;
      }

      case "done": {
        const el = streaming.get(msg.id) || thread.querySelector(`[data-id="${msg.id}"]`);
        if (el) {
          const t = el.querySelector(".msg-texte");
          if (t) t.textContent = msg.content;
          else el.textContent = msg.content;
          // L'heure d'envoi definitive vient du serveur : la bulle avait ete
          // creee au debut de la generation, quelques secondes plus tot.
          const h = el.querySelector(".heure");
          if (h && msg.created_at) h.replaceWith(elementHeure(msg.created_at));
          el.classList.remove("cursor");
        } else {
          renderMessage({
            id: msg.id, role: "assistant",
            content: msg.content, created_at: msg.created_at,
          });
        }
        streaming.delete(msg.id);
        if (msg.id > lastId) lastId = msg.id;
        scroll(false);
        break;
      }

      case "annule": {
        // Il a envoye un autre message pendant qu'elle ecrivait : la reponse
        // en cours est jetee cote serveur, et refaite avec les deux.
        const el = streaming.get(msg.id) || thread.querySelector(`[data-id="${msg.id}"]`);
        if (el) el.remove();
        streaming.delete(msg.id);
        break;
      }

      case "error": {
        const el = streaming.get(msg.id);
        if (el) { el.remove(); streaming.delete(msg.id); }
        bubble("error", msg.detail || "Erreur inconnue");
        if (!authed) {
          localStorage.removeItem(TOKEN_KEY);
          location.reload();
        }
        break;
      }
    }
  };

  ws.onclose = (ev) => {
    clearInterval(keepAlive);
    streaming.forEach((el) => el.classList.remove("cursor"));
    streaming.clear();

    if (ev.code === 4401) {
      localStorage.removeItem(TOKEN_KEY);
      location.reload();
      return;
    }

    setStatus("off", "hors ligne");
    setTimeout(connect, backoff);
    backoff = Math.min(backoff * 1.6, 20000);
  };

  ws.onerror = () => { try { ws.close(); } catch {} };
}

/* ---------- envoi ---------- */

/* ---------- pieces jointes ---------- */

const fichierInput = document.getElementById("fichier");
const btnJoindre = document.getElementById("joindre");
const jointeEl = document.getElementById("jointe");
const jointeApercu = document.getElementById("jointe-apercu");
const jointeInfo = document.getElementById("jointe-info");

let jointe = null; // { blob, kind, nom, apercu }

/* Redimensionnement avant envoi. Trois benefices : la liaison Tailscale
 * transporte 200 Ko au lieu de 4 Mo, le modele vision va nettement plus vite,
 * et le reencodage en JPEG regle au passage le HEIC des photos iPhone. */
function reduireImage(fichier, maxDim = 1280) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(fichier);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const echelle = Math.min(1, maxDim / Math.max(img.width, img.height));
      const c = document.createElement("canvas");
      c.width = Math.round(img.width * echelle);
      c.height = Math.round(img.height * echelle);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      c.toBlob(
        (b) => (b ? resolve(b) : reject(new Error("encodage impossible"))),
        "image/jpeg",
        0.85
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("image illisible"));
    };
    img.src = url;
  });
}

function retirerJointe() {
  if (jointe && jointe.apercu) URL.revokeObjectURL(jointe.apercu);
  jointe = null;
  jointeEl.hidden = true;
  jointeApercu.removeAttribute("src");
}

btnJoindre.addEventListener("click", () => fichierInput.click());
document.getElementById("jointe-annuler").addEventListener("click", retirerJointe);

fichierInput.addEventListener("change", async () => {
  const f = fichierInput.files[0];
  fichierInput.value = "";
  if (!f) return;

  const kind = f.type.startsWith("video/") ? "video" : "image";
  let blob = f;
  let nom = f.name || (kind === "video" ? "video.mp4" : "photo.jpg");

  if (kind === "image") {
    try {
      blob = await reduireImage(f);
      nom = "photo.jpg";
    } catch {
      // On tente quand meme l'original : le serveur tranchera.
    }
  }

  retirerJointe();
  jointe = { blob, kind, nom, apercu: URL.createObjectURL(blob) };
  jointeApercu.src = kind === "video" ? "/static/icons/icon-192.png" : jointe.apercu;
  jointeInfo.textContent =
    (kind === "video" ? "Vidéo" : "Photo") +
    " · " + (blob.size / 1048576).toFixed(1) + " Mo";
  jointeEl.hidden = false;
  input.focus();
});

async function envoyerAvecMedia(texte) {
  const j = jointe;
  const clientMsgId = uuid();
  const rep = reponseA;
  annulerReponse();
  const bulle = bubble("user", texte, {
    pending: true,
    clientMsgId,
    mediaUrl: j.apercu,
    mediaKind: j.kind,
    replyTo: rep && rep.id,
    replyToRole: rep && rep.role,
    replyToContent: rep && rep.texte,
  });

  // On ne libere pas l'apercu : la bulle s'en sert encore.
  jointe = null;
  jointeEl.hidden = true;
  jointeApercu.removeAttribute("src");

  input.value = "";
  autosize();
  scroll(true);
  sendBtn.disabled = true;
  btnJoindre.disabled = true;

  try {
    const formulaire = new FormData();
    formulaire.append("fichier", j.blob, j.nom);
    const reponse = await fetch("/api/media", {
      method: "POST",
      headers: { Authorization: "Bearer " + token },
      body: formulaire,
    });
    if (!reponse.ok) {
      let detail = "envoi refusé";
      try { detail = (await reponse.json()).detail || detail; } catch {}
      throw new Error(detail);
    }
    const { id } = await reponse.json();
    ws.send(JSON.stringify({
      type: "user_message",
      content: texte,
      client_msg_id: clientMsgId,
      client_id: clientId,
      media_id: id,
      reply_to: rep ? rep.id : null,
    }));
  } catch (e) {
    bulle.remove();
    bubble("error", "Envoi impossible : " + (e.message || ""));
  } finally {
    sendBtn.disabled = false;
    btnJoindre.disabled = false;
  }
}

/* ---------- envoi ---------- */

/* ---------- repondre a un message ---------- */
// Glisser une bulle vers la droite (telephone) ou double-cliquer (PC), comme
// sur une messagerie.

let reponseA = null;
const citationEnvoiEl = document.getElementById("citation-envoi");

function texteDeBulle(el) {
  const t = el.querySelector(".msg-texte");
  const brut = (t ? t.textContent : el.textContent) || "";
  if (brut.trim()) return brut.trim();
  return el.classList.contains("avec-media") ? "photo ou vidéo" : "";
}

function repondreA(el) {
  if (!el || !el.dataset.id || el.classList.contains("pending")) return;
  const role = el.classList.contains("assistant") ? "assistant" : "user";
  reponseA = { id: Number(el.dataset.id), role, texte: texteDeBulle(el).slice(0, 200) };
  document.getElementById("citation-envoi-qui").textContent =
    role === "assistant" ? "Réponse à Christina" : "Réponse à toi";
  document.getElementById("citation-envoi-texte").textContent = reponseA.texte;
  citationEnvoiEl.hidden = false;
  input.focus();
}

function annulerReponse() {
  reponseA = null;
  citationEnvoiEl.hidden = true;
}

document.getElementById("citation-envoi-annuler").addEventListener("click", annulerReponse);

thread.addEventListener("dblclick", (e) => {
  const el = e.target.closest(".msg.user, .msg.assistant");
  if (!el || e.target.closest(".citation")) return;
  const sel = window.getSelection && window.getSelection();
  if (sel) sel.removeAllRanges();
  repondreA(el);
});

let glisse = null;
thread.addEventListener("touchstart", (e) => {
  const el = e.target.closest(".msg.user, .msg.assistant");
  if (!el || e.touches.length !== 1) { glisse = null; return; }
  glisse = { el, x: e.touches[0].clientX, y: e.touches[0].clientY, dx: 0, actif: false };
}, { passive: true });

thread.addEventListener("touchmove", (e) => {
  if (!glisse) return;
  const dx = e.touches[0].clientX - glisse.x;
  const dy = e.touches[0].clientY - glisse.y;
  if (!glisse.actif) {
    // Un defilement vertical n'est pas un glissement.
    if (Math.abs(dy) > 12) { glisse = null; return; }
    if (dx < 12) return;
    glisse.actif = true;
    glisse.el.classList.remove("revient");
  }
  glisse.dx = Math.max(0, Math.min(dx, 80));
  glisse.el.style.transform = `translateX(${glisse.dx}px)`;
}, { passive: true });

function finGlisse() {
  if (!glisse) return;
  const { el, dx, actif } = glisse;
  glisse = null;
  if (!actif) return;
  el.classList.add("revient");
  el.style.transform = "";
  if (dx >= 55) repondreA(el);
}
thread.addEventListener("touchend", finGlisse);
thread.addEventListener("touchcancel", finGlisse);

function send() {
  const text = input.value.trim();
  if (!text && !jointe) return;

  if (jointe) {
    // Un media ne peut pas passer par la file d'attente hors ligne : il
    // faudrait persister le binaire, ce qui n'est pas le sujet ici.
    if (!authed || !ws || ws.readyState !== WebSocket.OPEN) {
      bubble("error", "Connexion requise pour envoyer une photo ou une vidéo.");
      return;
    }
    envoyerAvecMedia(text);
    return;
  }

  const clientMsgId = uuid();
  const rep = reponseA;
  bubble("user", text, {
    pending: true,
    clientMsgId,
    replyTo: rep && rep.id,
    replyToRole: rep && rep.role,
    replyToContent: rep && rep.texte,
  });
  enfiler({ content: text, client_msg_id: clientMsgId, reply_to: rep ? rep.id : null });
  annulerReponse();

  input.value = "";
  autosize();
  scroll(true);

  if (authed && ws && ws.readyState === WebSocket.OPEN) {
    viderLaFile();
  } else {
    setStatus("off", "hors ligne");
    if (!ws || ws.readyState === WebSocket.CLOSED) {
      backoff = 1000;
      connect();
    }
  }
}

function autosize() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 140) + "px";
}

sendBtn.addEventListener("click", send);
input.addEventListener("input", autosize);

// Tant qu'il tape, elle attend avant de repondre : un second message envoye
// juste apres le premier est lu avec lui. Un signal au plus toutes les 1,5 s,
// le serveur le considere valable 3,5 s.
let derniereFrappe = 0;
input.addEventListener("input", () => {
  if (!input.value.trim()) return;
  const t = Date.now();
  if (t - derniereFrappe < 1500) return;
  derniereFrappe = t;
  if (authed && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "frappe" }));
  }
});
input.addEventListener("keydown", (e) => {
  // Entree envoie sur desktop ; sur mobile on garde le retour a la ligne.
  const mobile = window.matchMedia("(pointer: coarse)").matches;
  if (e.key === "Enter" && !e.shiftKey && !mobile) {
    e.preventDefault();
    send();
  }
});

document.getElementById("logout").addEventListener("click", () => {
  localStorage.removeItem(TOKEN_KEY);
  location.reload();
});

// Le mobile suspend les sockets en arriere-plan : on reconnecte au retour.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && (!ws || ws.readyState === WebSocket.CLOSED)) {
    backoff = 1000;
    connect();
  }
});
window.addEventListener("online", () => { backoff = 1000; connect(); });

/* ---------- memoire : ce qu'elle sait de moi ---------- */

const panneau = document.getElementById("memoire");
const faitsToiEl = document.getElementById("faits-toi");
const faitsElleEl = document.getElementById("faits-elle");
const compteToiEl = document.getElementById("compte-toi");
const compteElleEl = document.getElementById("compte-elle");
const journalEl = document.getElementById("journal-proactif");
const notifEl = document.getElementById("notif");

async function api(chemin, options = {}) {
  const reponse = await fetch(chemin, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + token,
      ...(options.headers || {}),
    },
  });
  if (!reponse.ok) throw new Error(await reponse.text());
  return reponse.json();
}

function ligneFait(f) {
  const el = document.createElement("div");
  el.className = "fait" + (f.sujet === "christina" ? " fait-sien" : "");

  const corps = document.createElement("div");
  corps.className = "fait-corps";

  const texte = document.createElement("div");
  texte.className = "fait-texte";
  texte.textContent = f.content;

  const meta = document.createElement("div");
  meta.className = "fait-meta";
  const appartenance = f.sujet === "christina" ? "son goût à elle" : "sur toi";
  meta.textContent = `${appartenance} · ${f.kind}` + (f.verrouille ? " · verrouillé" : "");
  if (f.event_date) {
    const d = document.createElement("span");
    d.className = "fait-date";
    d.textContent = " · " + f.event_date;
    meta.appendChild(d);
  }

  corps.append(texte, meta);

  const corriger = document.createElement("button");
  corriger.className = "ghost";
  corriger.title = "Corriger";
  corriger.textContent = "✎";
  corriger.addEventListener("click", async () => {
    const nouveau = prompt("Corriger ce fait :", f.content);
    if (nouveau === null || !nouveau.trim() || nouveau === f.content) return;
    await api(`/api/facts/${f.id}`, {
      method: "PATCH",
      body: JSON.stringify({ content: nouveau.trim() }),
    });
    chargerFaits();
  });

  const oublier = document.createElement("button");
  oublier.className = "ghost";
  oublier.title = "Elle oublie ça";
  oublier.textContent = "×";
  oublier.addEventListener("click", async () => {
    if (!confirm("Elle oublie ce fait ?\n\n" + f.content)) return;
    await api(`/api/facts/${f.id}`, { method: "DELETE" });
    chargerFaits();
  });

  el.append(corps, corriger, oublier);
  return el;
}

async function chargerFaits() {
  const vider = (el) => (el.textContent = "");
  vider(faitsToiEl);
  vider(faitsElleEl);
  try {
    const { facts } = await api("/api/facts");
    // Deux memoires distinctes, deux sections : ce qu'elle a appris de l'utilisateur se
    // corrige, ses gouts a elle la definissent. Les melanger dans une seule
    // liste rendait le panneau illisible des qu'il s'est rempli.
    const remplir = (el, compteur, lot, vide) => {
      compteur.textContent = lot.length ? `· ${lot.length}` : "";
      if (!lot.length) {
        const d = document.createElement("div");
        d.className = "faits-vide";
        d.textContent = vide;
        el.appendChild(d);
        return;
      }
      lot.forEach((f) => el.appendChild(ligneFait(f)));
    };
    remplir(
      faitsToiEl, compteToiEl,
      facts.filter((f) => f.sujet !== "christina"),
      "Elle ne sait encore rien de toi. Les faits apparaissent au fil des conversations."
    );
    remplir(
      faitsElleEl, compteElleEl,
      facts.filter((f) => f.sujet === "christina"),
      "Aucun goût enregistré."
    );
  } catch {
    faitsToiEl.textContent = "Impossible de charger la mémoire.";
  }
}

async function chargerJournal() {
  journalEl.textContent = "";
  try {
    const { entries, autorise_maintenant, raison } = await api("/api/proactive/log?limit=25");
    const etat = document.createElement("div");
    etat.className = "journal-ligne";
    etat.textContent = autorise_maintenant
      ? "Elle peut écrire spontanément en ce moment."
      : "Elle ne peut pas écrire : " + raison;
    journalEl.appendChild(etat);

    entries.forEach((e) => {
      const l = document.createElement("div");
      l.className = "journal-ligne" + (e.ecrit ? " journal-ecrit" : "");
      const quand = e.created_at.slice(5, 16).replace("T", " ");
      l.textContent = `${quand} ${e.ecrit ? "écrit" : "silence"} — ${e.raison || ""}`;
      journalEl.appendChild(l);
    });
  } catch {
    journalEl.textContent = "Journal indisponible.";
  }
}

/* ---------- notifications push ---------- */

function base64UrlVersUint8(base64) {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const brut = atob((base64 + padding).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from([...brut].map((c) => c.charCodeAt(0)));
}

async function abonner() {
  const { key, configure } = await api("/api/push/key");
  if (!configure || !key) throw new Error("push non configuré côté serveur");
  const reg = await navigator.serviceWorker.ready;
  const abo = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: base64UrlVersUint8(key),
  });
  // Le meme identifiant d'appareil que celui annonce a l'ouverture du
  // WebSocket : c'est ainsi que le serveur sait ne pas notifier un appareil
  // qui a deja la conversation sous les yeux.
  await api("/api/push/subscribe", {
    method: "POST",
    body: JSON.stringify({ ...abo.toJSON(), client_id: clientId }),
  });
}

/* Les notifications marchent : il n'y a plus de bouton pour les activer, ni
   d'envoi de test. Reste un etat, et un bouton qui n'apparait que s'il y a
   quelque chose a faire — un nouvel appareil, une reinstallation de la PWA,
   ou un abonnement expire par le navigateur. Sans ce filet, un abonnement
   perdu serait definitif et silencieux. */
async function etatNotifications() {
  const ligne = (texte, aFaire = false, bouton = null) => {
    notifEl.className = "notif" + (aFaire ? " a-faire" : "");
    notifEl.textContent = "";
    const p = document.createElement("span");
    p.className = "pastille";
    const t = document.createElement("span");
    t.textContent = texte;
    notifEl.append(p, t);
    if (bouton) notifEl.appendChild(bouton);
  };

  if (!("Notification" in window) || !("serviceWorker" in navigator)) {
    ligne("Indisponibles sur cet appareil", true);
    return;
  }
  if (Notification.permission === "denied") {
    ligne("Refusées — à réautoriser dans les réglages du navigateur", true);
    return;
  }

  const reg = await navigator.serviceWorker.getRegistration();
  const abo = reg && (await reg.pushManager.getSubscription());

  if (abo && Notification.permission === "granted") {
    ligne("Actives sur cet appareil");
    return;
  }

  // Permission deja accordee mais abonnement absent : on repare sans rien
  // demander. C'est le cas apres une reinstallation de l'app.
  if (Notification.permission === "granted") {
    try {
      await abonner();
      ligne("Actives sur cet appareil");
      return;
    } catch { /* on retombe sur le bouton ci-dessous */ }
  }

  const btn = document.createElement("button");
  btn.textContent = "Activer";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    btn.textContent = "…";
    try {
      if ((await Notification.requestPermission()) !== "granted") {
        ligne("Refusées — à réautoriser dans les réglages du navigateur", true);
        return;
      }
      await abonner();
      ligne("Actives sur cet appareil");
    } catch (e) {
      ligne("Échec : " + (e.message || "").slice(0, 50), true);
    }
  });
  ligne("Inactives sur cet appareil", true, btn);
}

// Chaque passage au premier plan ou en arriere-plan est signale : c'est ce qui
// decide si une notification part.
document.addEventListener("visibilitychange", () => {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(
      JSON.stringify({
        type: "visibilite",
        visible: document.visibilityState === "visible",
      })
    );
  }
});

/* Rattache l'abonnement existant a cet appareil.
 *
 * Les abonnements crees avant que le serveur ne retienne l'identifiant
 * d'appareil n'en ont pas, et le serveur ne peut donc pas savoir qu'il ne faut
 * pas les notifier. Un envoi a l'ouverture suffit a les rattacher : la route
 * fait un upsert sur l'endpoint, la rejouer ne cree rien. */
async function synchroniserAbonnement() {
  try {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    const reg = await navigator.serviceWorker.getRegistration();
    const abo = reg && (await reg.pushManager.getSubscription());
    if (!abo) return;
    await api("/api/push/subscribe", {
      method: "POST",
      body: JSON.stringify({ ...abo.toJSON(), client_id: clientId }),
    });
  } catch {
    // Sans reseau ou sans service worker : ce n'est pas bloquant.
  }
}

/* ---------- themes ---------- */

// Les apercus reprennent les couleurs reelles de chaque palette : fond,
// bulle a elle, accent. C'est plus parlant qu'un nom.
const THEMES = [
  { id: "nuit",    nom: "Nuit",    fond: "#0e1424", them: "#1c2740", me: "#3b6ef0" },
  { id: "ardoise", nom: "Ardoise", fond: "#101114", them: "#23252b", me: "#2f6df6" },
  { id: "encre",   nom: "Encre",   fond: "#000000", them: "#16181e", me: "#4b7dff" },
  { id: "foret",   nom: "Forêt",   fond: "#0d1a15", them: "#1a3029", me: "#2f9e6b" },
  { id: "aube",    nom: "Aube",    fond: "#1a1310", them: "#2e2219", me: "#e07a3f" },
  { id: "clair",   nom: "Clair",   fond: "#f5f6fa", them: "#ebedf2", me: "#2f6df6" },
  { id: "auto",    nom: "Auto",    fond: "#0e1424", them: "#f5f6fa", me: "#2f6df6" },
];
const THEME_KEY = "theme";
const clairSysteme = window.matchMedia("(prefers-color-scheme: light)");

function themeChoisi() {
  try { return localStorage.getItem(THEME_KEY) || "nuit"; } catch { return "nuit"; }
}

function themeEffectif(choix) {
  if (choix !== "auto") return choix;
  return clairSysteme.matches ? "clair" : "nuit";
}

function appliquerTheme(choix) {
  const effectif = themeEffectif(choix);
  document.documentElement.dataset.theme = effectif;
  try { localStorage.setItem(THEME_KEY, choix); } catch {}

  // La barre d'etat d'iOS et la barre de titre d'Android suivent theme-color.
  // Sans mise a jour, elles restent sur la couleur du theme precedent et la
  // PWA se retrouve avec un bandeau depareille.
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.content = getComputedStyle(document.documentElement)
      .getPropertyValue("--panel").trim() || "#0e1424";
  }
  rendreThemes();
}

function rendreThemes() {
  const conteneur = document.getElementById("themes");
  if (!conteneur) return;
  const choix = themeChoisi();
  conteneur.textContent = "";
  THEMES.forEach((t) => {
    const b = document.createElement("button");
    b.className = "theme";
    b.type = "button";
    b.setAttribute("aria-pressed", String(t.id === choix));

    const apercu = document.createElement("span");
    apercu.className = "theme-apercu";
    [t.fond, t.them, t.me].forEach((c, i) => {
      const bande = document.createElement("i");
      if (i === 2) bande.className = "accent";
      bande.style.background = c;
      apercu.appendChild(bande);
    });

    const nom = document.createElement("span");
    nom.textContent = t.nom;

    b.append(apercu, nom);
    b.addEventListener("click", () => appliquerTheme(t.id));
    conteneur.appendChild(b);
  });
}

// Le systeme bascule clair/sombre pendant que l'app est ouverte : en mode
// auto, on suit sans recharger.
clairSysteme.addEventListener("change", () => {
  if (themeChoisi() === "auto") appliquerTheme("auto");
});
appliquerTheme(themeChoisi());

document.getElementById("open-memoire").addEventListener("click", () => {
  panneau.hidden = false;
  rendreThemes();
  chargerFaits();
  chargerJournal();
  etatNotifications();
});
document.getElementById("close-memoire").addEventListener("click", () => {
  panneau.hidden = true;
});

/* ---------- installation (PWA) ---------- */

// Le service worker est servi depuis la racine pour couvrir toute l'app.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/sw.js")
      .then(() => synchroniserAbonnement())
      .catch(() => {
        // Sans HTTPS il n'y a pas de secure context, donc pas de service
        // worker : l'app reste utilisable, simplement pas installable.
      });
  });
}

function estInstallee() {
  return (
    window.matchMedia("(display-mode: standalone)").matches ||
    window.navigator.standalone === true
  );
}

function afficherIndiceInstallation() {
  const hint = document.getElementById("ios-hint");
  if (!hint) return;

  const iOS = /iPad|iPhone|iPod/.test(navigator.userAgent);
  let dejaVu = false;
  try { dejaVu = localStorage.getItem(HINT_KEY) === "1"; } catch {}

  // Sur iOS, l'ajout a l'ecran d'accueil conditionne les notifications push,
  // donc la proactivite. Safari n'expose pas beforeinstallprompt : il faut
  // expliquer le geste a la main.
  if (iOS && !estInstallee() && !dejaVu) {
    hint.hidden = false;
  }

  document.getElementById("ios-hint-close").addEventListener("click", () => {
    hint.hidden = true;
    try { localStorage.setItem(HINT_KEY, "1"); } catch {}
  });
}

/* ---------- demarrage ---------- */

gateForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const value = tokenInput.value.trim();
  if (!value) return;
  token = value;
  localStorage.setItem(TOKEN_KEY, token);
  start();
});

function start() {
  gate.hidden = true;
  appEl.hidden = false;
  afficherIndiceInstallation();
  connect();
}

if (token) {
  start();
} else {
  gate.hidden = false;
  appEl.hidden = true;
  tokenInput.focus();
}
