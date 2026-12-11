// Genesis service worker: makes the site installable and opens instantly.
// Network first for everything (prices and the model must be fresh); the cache is only a fallback when offline.
const CACHE = "genesis-v3";
const SHELL = ["./", "index.html", "terminal.js", "engine.js", "candles.js", "charts.js", "app.js", "trade.html", "trade.js", "book.js", "model.json", "patterns.json", "manifest.webmanifest", "icon-192.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).catch(() => {})); self.skipWaiting(); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;   // exchanges, Kalshi, news: never cached
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request).then(r => r || caches.match("index.html"))));
});
