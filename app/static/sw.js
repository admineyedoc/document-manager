// Service worker for the installed app (Android "Install app", desktop Chrome/Edge).
// - Share to Document Manager: Android sends shared files as a POST to /share. They're held here, in this browser's
//   storage, until the page has uploaded them, so nothing is lost if the person has to sign in or unlock first.
// - An "offline" page when the server can't be reached, instead of the browser's error page.
// Nothing else is cached: documents are private and always come from the server.
"use strict";

const DB = "dm-share", STORE = "files";
const TYPES = { "application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png", "image/heic": "heic", "image/heif": "heif",
  "image/webp": "webp", "image/gif": "gif", "image/tiff": "tif", "image/bmp": "bmp" };
const KNOWN = /\.(pdf|png|jpe?g|tiff?|bmp|gif|webp|heic|heif)$/i;

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE, { autoIncrement: true });
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function keep(files) {
  const db = await openDb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    for (const f of files) {
      let name = (f.name || "").split(/[\\/]/).pop() || "Shared document";
      if (!KNOWN.test(name) && TYPES[f.type]) name += "." + TYPES[f.type];  // e.g. Android content names with no extension
      tx.objectStore(STORE).add({ name, type: f.type, blob: f, at: Date.now() });
    }
    tx.oncomplete = resolve;
    tx.onerror = () => reject(tx.error);
  });
  db.close();
}

async function receiveShare(request) {
  try {
    const form = await request.formData();
    const files = form.getAll("files").filter((f) => f && typeof f !== "string" && f.size);
    if (!files.length) return Response.redirect("/?shared=none", 303);
    await keep(files);
    return Response.redirect("/?shared=" + files.length, 303);
  } catch (e) {
    return Response.redirect("/?shared=lost", 303);
  }
}

const OFFLINE = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#2f6fde">
<title>Offline · Document Manager</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
background:#f6f7f9;color:#1c2330;padding:24px;text-align:center}@media(prefers-color-scheme:dark){body{background:#111418;color:#e6e9ee}}
img{width:64px;height:64px}h1{font-size:18px;margin:16px 0 6px}p{margin:0 0 18px;color:#6b7484}
button{font:inherit;font-weight:600;border:0;border-radius:10px;background:#2f6fde;color:#fff;padding:10px 22px}</style></head>
<body><main><img src="data:image/svg+xml,${encodeURIComponent(`<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'><rect width='64' height='64' rx='14' fill='#2f6fde'/><path d='M22.5 17h16.5l9 9v24.5a3.5 3.5 0 0 1-3.5 3.5h-22a3.5 3.5 0 0 1-3.5-3.5v-30a3.5 3.5 0 0 1 3.5-3.5z' fill='#fff'/></svg>`)}" alt="">
<h1>Can't reach Document Manager</h1><p>Check your connection, or whether the server is on, then try again.</p>
<button onclick="location.reload()">Try again</button></main></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  const req = event.request, url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.method === "POST" && url.pathname === "/share") {
    event.respondWith(receiveShare(req));
  } else if (req.mode === "navigate" && req.method === "GET") {
    event.respondWith(fetch(req).catch(() => new Response(OFFLINE, { headers: { "Content-Type": "text/html; charset=utf-8" } })));
  }
});
