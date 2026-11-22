/* Service worker: shows Web Push notifications only (issue #32).
 *
 * Payloads are fixed by the core (title, body, same-origin path) and carry no
 * user data. Nothing is cached here. The worker never fetches or stores
 * anything else.
 */
'use strict';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

// The app lives under this worker's scope (e.g. /app/). Payload paths like
// '/approvals' are resolved inside it; anything else opens the app root.
function appUrl(path) {
  const ok = typeof path === 'string' && /^\/[A-Za-z0-9_\-/]*$/.test(path) && !path.startsWith('//');
  return new URL(ok ? path.slice(1) : '', self.registration.scope).href;
}

self.addEventListener('push', (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = {};
  }
  const title = typeof data.title === 'string' ? data.title.slice(0, 80) : 'Notification';
  const body = typeof data.body === 'string' ? data.body.slice(0, 200) : '';
  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      icon: new URL('icon.png', self.registration.scope).href,
      data: { url: appUrl(data.url) },
    }),
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = new URL(
    (event.notification.data && event.notification.data.url) || appUrl('/'),
    self.location.origin,
  );
  if (target.origin !== self.location.origin) return;
  event.waitUntil(
    (async () => {
      // Only windows this worker controls (inside its scope) can be navigated.
      const windows = await self.clients.matchAll({ type: 'window' });
      const mine = windows.find((w) => w.url.startsWith(self.registration.scope));
      if (mine) {
        try {
          const navigated = await mine.navigate(target.href);
          return (navigated || mine).focus();
        } catch (e) {
          // Fall through to a new window.
        }
      }
      return self.clients.openWindow(target.href);
    })(),
  );
});
