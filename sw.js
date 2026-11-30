/* DD Hunt Tracker service worker - Web Push + app badge only.
 * No fetch handler, no caching: Streamlit and the login page are untouched.
 * Apple rule: every push MUST show a visible notification (no silent push). */
const SW_VERSION = "2026-11-29-1";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

async function setBadgeFromShown() {
  try {
    const shown = await self.registration.getNotifications();
    if (self.navigator && self.navigator.setAppBadge) {
      await self.navigator.setAppBadge(Math.max(1, shown.length));
    }
  } catch (e) { /* badge is best-effort */ }
}

async function clearBadge() {
  try { if (self.navigator && self.navigator.clearAppBadge) await self.navigator.clearAppBadge(); } catch (e) {}
}

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data ? event.data.text() : "" }; }
  const title = data.title || "DD Hunt Tracker";
  const options = {
    body: data.body || "Open DD Hunt Tracker for today's numbers.",
    icon: "/icon-192.png",
    badge: "/icon-192.png",
    tag: data.tag || undefined,
    data: { url: data.url || "/?today=1" },
  };
  event.waitUntil((async () => {
    await self.registration.showNotification(title, options);   // always visible
    await setBadgeFromShown();
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/?today=1";
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    let target = null;
    for (const w of wins) { if (new URL(w.url).origin === self.location.origin) { target = w; break; } }
    if (target) {
      try { await target.focus(); if (target.navigate) await target.navigate(url); } catch (e) {}
    } else {
      await self.clients.openWindow(url);
    }
    await clearBadge();
  })());
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "clear") {
    event.waitUntil((async () => {
      const shown = await self.registration.getNotifications();
      shown.forEach((n) => n.close());
      await clearBadge();
    })());
  }
});
