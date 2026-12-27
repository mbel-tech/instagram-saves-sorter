// saves-__VERSION__ : keeps the dashboard usable offline. Map tiles are never cached.
const CACHE = "saves-__VERSION__";
const THUMBS = "saves-thumbs";  // not tied to a version: thumbnails survive each new publish
const BIG = "saves-big";  // the scrapbook's sharp photos, kept the same way
const SHELL = ["./", "app.js", "logic.js", "scrapbook.js", "app.css", "scrapbook.css", "fonts/mansalva.woff2", "fonts/special-elite.woff2",
  "data/scrapbook.json", "placeholder.svg", "manifest.webmanifest",
  "icon-180.png", "icon-512.png", "data/index.json"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith("saves-") && k !== CACHE && k !== THUMBS && k !== BIG)
      .map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Only keep real answers from this site: never a login page from an expired Cloudflare Access session.
const keep = (r) => r && r.ok && r.type === "basic" && !r.redirected;

async function networkFirst(req) {
  const c = await caches.open(CACHE);
  let r;
  try {
    r = await fetch(req);
  } catch {
    // Really offline (or Access redirected a data request to its login on another site): use the saved copy.
    const hit = await c.match(req, { ignoreSearch: true });
    if (hit) return hit;
    throw new Error("offline");
  }
  if (keep(r)) c.put(req, r.clone());
  // Anything else (the Access login redirect, 401/403) goes to the browser, so you can log in again
  // instead of being stuck on an old copy.
  return r;
}

async function cacheFirst(req, name) {
  const c = await caches.open(name);
  const hit = await c.match(req);
  if (hit) return hit;
  const r = await fetch(req);
  if (keep(r)) c.put(req, r.clone());
  return r;
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== self.location.origin) return; // tiles and Maps links go straight out
  const path = url.pathname;
  if (/\/thumbs\//.test(path)) e.respondWith(cacheFirst(e.request, THUMBS));
  else if (/\/big\//.test(path)) e.respondWith(cacheFirst(e.request, BIG));
  else if (/\/(leaflet|fonts)\//.test(path)) e.respondWith(cacheFirst(e.request, CACHE));
  else e.respondWith(networkFirst(e.request));  // cards change with each publish: newest when online
});
