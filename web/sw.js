/* Service worker — volontairement minimal et sans risque.
 *
 * Un service worker mal concu peut servir eternellement une version perimee,
 * et c'est tres penible a rattraper sur iOS. Celui-ci est donc *toujours*
 * network-first : le cache ne sert que de repli hors ligne, jamais de source
 * prioritaire. Une correction du CSS ou du JS arrive donc immediatement des
 * que le telephone est joignable.
 *
 * Son role reel : permettre l'installation sur l'ecran d'accueil (condition
 * des notifications push sur iOS, donc de la proactivite en phase 3) et
 * afficher la coquille de l'app meme quand le PC est eteint.
 */

const CACHE = "amadeus-shell-v3";

const COQUILLE = [
  "/",
  "/static/themes.css",
  "/static/style.css",
  "/static/app.js",
  "/static/voix.js",
  "/static/voix-worklet.js",
  "/static/manifest.json",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/icon-512-maskable.png",
  "/static/icons/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      // addAll echoue en bloc si une seule ressource manque : on tolere.
      .then((cache) => Promise.allSettled(COQUILLE.map((u) => cache.add(u))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((cles) =>
        Promise.all(cles.filter((c) => c !== CACHE).map((c) => caches.delete(c)))
      )
      .then(() => self.clients.claim())
  );
});

/* Notifications push : le seul canal qui atteint le telephone quand l'app est
 * fermee. Sans lui, la proactivite ne sert a rien. */
self.addEventListener("push", (event) => {
  let donnees = { titre: "Christina", corps: "" };
  try {
    if (event.data) donnees = { ...donnees, ...event.data.json() };
  } catch {
    if (event.data) donnees.corps = event.data.text();
  }

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((fenetres) => {
        // Si l'app est ouverte au premier plan sur CET appareil, le message
        // est deja visible dans la conversation : pas de banniere redondante.
        //
        // On ne teste plus `f.focused`, seulement la visibilite : dans une PWA
        // iOS, `focused` vaut regulierement faux alors que l'app est bien au
        // premier plan, et la notification passait quand meme. C'est le filet
        // de secours — le cas normal est traite cote serveur, qui n'envoie
        // rien du tout aux appareils dont le WebSocket est ouvert.
        const auPremierPlan = fenetres.some(
          (f) => f.visibilityState === "visible"
        );
        if (auPremierPlan) return undefined;

        return self.registration.showNotification(donnees.titre || "Christina", {
          body: donnees.corps || "",
          icon: "/static/icons/icon-192.png",
          badge: "/static/icons/icon-192.png",
          // Un tag unique par message : deux notifications ne s'ecrasent pas.
          tag: "compagnon-" + (donnees.msg_id || Date.now()),
          data: { url: donnees.url || "/" },
          renotify: false,
        });
      })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const cible = (event.notification.data && event.notification.data.url) || "/";

  // Si l'app est deja ouverte quelque part, on la remet au premier plan
  // plutot que d'ouvrir un deuxieme onglet.
  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((fenetres) => {
        for (const f of fenetres) {
          if (f.url.includes(self.location.origin) && "focus" in f) return f.focus();
        }
        return self.clients.openWindow(cible);
      })
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // L'API et le WebSocket ne doivent jamais etre interceptes ni caches :
  // ce sont des donnees vivantes, et la conversation est deja persistee
  // cote serveur.
  if (url.pathname.startsWith("/api") || url.pathname.startsWith("/ws")) return;

  event.respondWith(
    fetch(req)
      .then((reponse) => {
        if (reponse && reponse.ok) {
          const copie = reponse.clone();
          caches.open(CACHE).then((cache) => cache.put(req, copie));
        }
        return reponse;
      })
      .catch(() =>
        caches.match(req).then((r) => {
          if (r) return r;
          // Navigation hors ligne : on rend la coquille.
          if (req.mode === "navigate") return caches.match("/");
          return Response.error();
        })
      )
  );
});
