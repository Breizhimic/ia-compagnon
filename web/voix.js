/* Appel vocal cote navigateur.
 *
 * Capture : AudioWorklet -> reechantillonnage vers 16 kHz -> entiers 16 bits
 * -> WebSocket binaire. C'est exactement le format attendu par Whisper, donc
 * aucun decodage cote serveur.
 *
 * Lecture : les trames PCM recues sont mises en file et ordonnancees sur
 * l'horloge de l'AudioContext. Les enchainer sur `currentTime` plutot que sur
 * des minuteurs evite les micro-silences entre deux phrases.
 */

const TAUX_MICRO = 16000;

const appelEl = document.getElementById("appel");
const btnAppel = document.getElementById("btn-appel");
const btnRaccrocher = document.getElementById("raccrocher");
const etatEl = document.getElementById("appel-etat");
const sousTitreEl = document.getElementById("appel-soustitre");

let wsVoix = null;
let contexteAudio = null;
let fluxMicro = null;
let noeudCapture = null;
let tauxSortie = 24000;
let prochainInstant = 0;
let sourcesEnCours = [];

/* `humeur` pilote l'animation du halo : "parle" quand c'est elle, "ecoute"
   quand c'est lui, rien au repos. Passer par une classe plutot que par du
   style en ligne laisse toute l'animation dans la feuille. */
function etat(texte, sous, humeur = "") {
  etatEl.textContent = texte;
  if (sous !== undefined) sousTitreEl.textContent = sous;
  appelEl.classList.toggle("parle", humeur === "parle");
  appelEl.classList.toggle("ecoute", humeur === "ecoute");
}

/* ---------- lecture ---------- */

function jouer(pcm) {
  if (!contexteAudio) return;
  const entiers = new Int16Array(pcm);
  const flottants = new Float32Array(entiers.length);
  for (let i = 0; i < entiers.length; i++) flottants[i] = entiers[i] / 32768;

  const tampon = contexteAudio.createBuffer(1, flottants.length, tauxSortie);
  tampon.copyToChannel(flottants, 0);

  const source = contexteAudio.createBufferSource();
  source.buffer = tampon;
  source.connect(contexteAudio.destination);

  // On enchaine sur l'horloge audio, jamais sur setTimeout : c'est ce qui
  // evite les blancs entre deux phrases.
  const maintenant = contexteAudio.currentTime;
  if (prochainInstant < maintenant) prochainInstant = maintenant + 0.02;
  source.start(prochainInstant);
  prochainInstant += tampon.duration;

  sourcesEnCours.push(source);
  source.onended = () => {
    sourcesEnCours = sourcesEnCours.filter((s) => s !== source);
  };
}

function couperLaVoix() {
  sourcesEnCours.forEach((s) => {
    try { s.stop(); } catch {}
  });
  sourcesEnCours = [];
  prochainInstant = 0;
}

/* ---------- capture ---------- */

// Reechantillonnage par moyenne de fenetre : le moteur audio tourne en
// general a 48 kHz, Whisper veut du 16 kHz.
function versSeizeKilo(echantillons, tauxEntree) {
  if (tauxEntree === TAUX_MICRO) return echantillons;
  const ratio = tauxEntree / TAUX_MICRO;
  const sortie = new Float32Array(Math.floor(echantillons.length / ratio));
  for (let i = 0; i < sortie.length; i++) {
    const debut = Math.floor(i * ratio);
    const fin = Math.min(Math.floor((i + 1) * ratio), echantillons.length);
    let somme = 0;
    for (let j = debut; j < fin; j++) somme += echantillons[j];
    sortie[i] = fin > debut ? somme / (fin - debut) : 0;
  }
  return sortie;
}

function versPcm16(flottants) {
  const sortie = new Int16Array(flottants.length);
  for (let i = 0; i < flottants.length; i++) {
    const v = Math.max(-1, Math.min(1, flottants[i]));
    sortie[i] = v * 32767;
  }
  return sortie.buffer;
}

/* ---------- appel ---------- */

/* Sur iOS, un AudioContext ne demarre que s'il est cree pendant un geste de
 * l'utilisateur. La boite de dialogue du micro consomme ce geste : cree apres
 * getUserMedia, le contexte reste suspendu et rien ne sort des haut-parleurs.
 * On le cree donc en tout premier, avant le moindre await, et on le debloque
 * avec un tampon muet. */
function ouvrirContexteAudio() {
  if (!contexteAudio || contexteAudio.state === "closed") {
    contexteAudio = new (window.AudioContext || window.webkitAudioContext)();
  }
  contexteAudio.resume().catch(() => {});
  const muet = contexteAudio.createBufferSource();
  muet.buffer = contexteAudio.createBuffer(1, 1, 22050);
  muet.connect(contexteAudio.destination);
  muet.start(0);
  return contexteAudio;
}

async function demarrerAppel() {
  if (wsVoix) return;

  // Avant tout await : c'est la condition pour que le son sorte sur iOS.
  ouvrirContexteAudio();

  appelEl.hidden = false;
  etat("Connexion…", "");

  try {
    fluxMicro = await navigator.mediaDevices.getUserMedia({
      audio: {
        // Indispensable : sans annulation d'echo, elle s'entend parler et
        // se coupe elle-meme la parole en boucle.
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      },
    });
  } catch (e) {
    etat("Micro refusé", e.message || "");
    return;
  }

  await contexteAudio.resume().catch(() => {});

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  wsVoix = new WebSocket(`${proto}//${location.host}/ws/voix`);
  wsVoix.binaryType = "arraybuffer";

  wsVoix.onopen = () => {
    wsVoix.send(JSON.stringify({ type: "auth", token }));
  };

  wsVoix.onmessage = async (ev) => {
    if (ev.data instanceof ArrayBuffer) {
      jouer(ev.data);
      return;
    }
    const msg = JSON.parse(ev.data);
    switch (msg.type) {
      case "chargement":
        etat("Elle décroche…", "");
        break;
      case "pret":
        tauxSortie = msg.taux_sortie || 24000;
        etat("En ligne", "parle quand tu veux");
        await brancherMicro();
        break;
      case "parole_debut":
        etat("Elle t'écoute", "", "ecoute");
        break;
      case "parole_fin":
        etat("Elle réfléchit…", "");
        break;
      case "transcription":
        sousTitreEl.textContent = msg.texte;
        break;
      case "reponse_debut":
        etat("Elle parle", "", "parle");
        break;
      case "reponse_fin":
        etat("En ligne", "parle quand tu veux", "");
        break;
      case "interruption":
        couperLaVoix();
        break;
      case "tour_vide":
        etat("En ligne", "je n'ai rien compris, redis-le ?");
        break;
      case "erreur":
        etat("Erreur", msg.detail || "");
        break;
    }
  };

  wsVoix.onclose = () => terminerAppel(false);
  wsVoix.onerror = () => etat("Connexion perdue", "");
}

let workletCharge = false;

async function brancherMicro() {
  // Le contexte est reutilise d'un appel a l'autre : recharger le module y
  // leverait une erreur.
  if (!workletCharge) {
    await contexteAudio.audioWorklet.addModule("/static/voix-worklet.js");
    workletCharge = true;
  }
  const source = contexteAudio.createMediaStreamSource(fluxMicro);
  noeudCapture = new AudioWorkletNode(contexteAudio, "capture-micro");

  noeudCapture.port.onmessage = (e) => {
    if (!wsVoix || wsVoix.readyState !== WebSocket.OPEN) return;
    const reduits = versSeizeKilo(e.data, contexteAudio.sampleRate);
    wsVoix.send(versPcm16(reduits));
  };

  source.connect(noeudCapture);
  // Le worklet doit etre relie a la destination pour que le graphe tourne,
  // mais on ne veut rien entendre : gain a zero.
  const muet = contexteAudio.createGain();
  muet.gain.value = 0;
  noeudCapture.connect(muet).connect(contexteAudio.destination);
}

function terminerAppel(prevenirServeur = true) {
  if (prevenirServeur && wsVoix && wsVoix.readyState === WebSocket.OPEN) {
    try { wsVoix.send(JSON.stringify({ type: "raccrocher" })); } catch {}
  }
  couperLaVoix();
  if (noeudCapture) { try { noeudCapture.disconnect(); } catch {} noeudCapture = null; }
  // Le micro est relache : l'indicateur orange d'iOS doit s'eteindre des
  // qu'on raccroche.
  if (fluxMicro) { fluxMicro.getTracks().forEach((t) => t.stop()); fluxMicro = null; }
  // L'AudioContext, lui, est conserve : le rouvrir demanderait un nouveau
  // geste utilisateur, et le garder ne consomme rien d'audible.
  if (contexteAudio) { contexteAudio.suspend().catch(() => {}); }
  if (wsVoix) { try { wsVoix.close(); } catch {} wsVoix = null; }
  appelEl.hidden = true;
}

btnAppel.addEventListener("click", demarrerAppel);
btnRaccrocher.addEventListener("click", () => terminerAppel(true));
