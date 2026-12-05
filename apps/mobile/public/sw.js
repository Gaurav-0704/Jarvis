/* Service worker: Web Push notifications (issue #32) and the offline app
 * shell (issue #145, ADR 0031).
 *
 * Push payloads are fixed by the core (title, body, same-origin path) and
 * carry no user data.
 *
 * Offline shell: the core runs on the owner's laptop, which sleeps. So the
 * app can still open and say so, this worker caches exactly two things:
 * - the app shell (the HTML every /app/ page is), fetched network-first so a
 *   deploy shows up at once, served from the cache only when the network
 *   fails;
 * - the hashed, immutable static files under /app/_expo/static/.
 * It never handles API requests (they are outside its scope), non-GET
 * requests or other origins, so no data, token or response body from the
 * API is ever cached.
 */
'use strict';

const SHELL_CACHE = 'shell-v1';
const STATIC_CACHE = 'static-v1';
const KEEP = new Set([SHELL_CACHE, STATIC_CACHE]);
const MAX_STATIC = 60;

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) =>
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (!KEEP.has(name)) await caches.delete(name);
      }
      await self.clients.claim();
    })(),
  ),
);

function scopePath() {
  return new URL(self.registration.scope).pathname;
}

async function shell(request) {
  const cache = await caches.open(SHELL_CACHE);
  const key = self.registration.scope;
  try {
    const response = await fetch(request);
    const type = response.headers.get('content-type') || '';
    if (response.ok && response.type === 'basic' && type.startsWith('text/html')) {
      await cache.put(key, response.clone());
    }
    return response;
  } catch (err) {
    const cached = await cache.match(key);
    if (cached) return cached;
    throw err;
  }
}

async function staticFile(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok && response.type === 'basic') {
    await cache.put(request, response.clone());
    const keys = await cache.keys();
    for (const old of keys.slice(0, Math.max(0, keys.length - MAX_STATIC))) {
      await cache.delete(old);
    }
  }
  return response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  const base = scopePath();
  if (!url.pathname.startsWith(base)) return; // the API: never touched
  if (request.mode === 'navigate') {
    event.respondWith(shell(request));
  } else if (url.pathname.startsWith(`${base}_expo/static/`)) {
    event.respondWith(staticFile(request));
  }
});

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
