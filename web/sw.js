"use strict";
// Spider Lab's service worker: it makes the page installable ("Add to Home Screen"), shows the server's pushes
// (decisions, discoveries, issues: see mc/notify.py) and the page's own notifications, and opens the right page when
// one is tapped. It caches nothing and never touches the API.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.title || "Spider Lab", {
    body: d.body || "", tag: d.tag || undefined, data: { url: d.url || "/" },
    icon: "/static/icon-192.png", badge: "/static/icon-192.png",
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const data = e.notification.data || {};
  const url = data.url || (data.sid ? `/#s=${encodeURIComponent(data.sid)}` : "/");
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const w of wins) {
      await w.focus();
      w.postMessage(data.sid && !data.url ? { open: data.sid } : { go: url });
      return;
    }
    await self.clients.openWindow(url);
  })());
});
