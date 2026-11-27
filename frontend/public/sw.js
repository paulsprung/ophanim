// Nur für Push-Nachrichten. Kein Zwischenspeicher, damit nie alte Bilder oder Rechte angezeigt werden.
self.addEventListener("push", (e) => {
  const d = e.data ? e.data.json() : {};
  e.waitUntil(self.registration.showNotification(d.title || "Ophanim", {
    body: d.body, image: d.image || undefined, icon: "/icon.svg", tag: d.tag || undefined, data: { url: d.url || "/" }, requireInteraction: true,
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data.url, self.location.origin);
  if (url.origin !== self.location.origin) return;
  e.waitUntil(clients.matchAll({ type: "window" }).then((list) => {
    const w = list[0];
    return w ? w.focus().then(() => w.navigate(url.href)) : clients.openWindow(url.href);
  }));
});
