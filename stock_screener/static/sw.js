// 離線快取:同網域的檔案「網路優先」,連線時永遠拿最新的選股結果,離線時改用上次存下的版本。
// 外部 API(FinMind 即時診斷、瀏覽計數器)不經過快取。
const CACHE = "stock-screener-v2";
const CORE = ["./", "./index.html", "./us_fundamentals.json", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(CORE)).catch(() => {}).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin || url.pathname.endsWith(".mp4")) return;   // 影片用串流,不快取
  e.respondWith(fetch(req).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(c => c.put(req, copy)); }
    return res;
  }).catch(() => caches.match(req, {ignoreSearch: true})
    .then(hit => hit || (req.mode === "navigate" ? caches.match("./index.html") : Response.error()))));
});
