"use strict";
// Spider Lab's service worker: it makes the page installable ("Add to Home Screen") and shows
// notifications that open the right session. It caches nothing and never touches the API.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const sid = (e.notification.data || {}).sid;
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const w of wins) {
      await w.focus();
      if (sid) w.postMessage({ open: sid });
      return;
    }
    await self.clients.openWindow(sid ? `/#s=${encodeURIComponent(sid)}` : "/");
  })());
});
