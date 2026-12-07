/* Service worker: Web Push notifications (issue #32) and the offline app
 * shell (issue #145, ADR 0031).
 *
 * Push payloads are fixed by the core (title, body, same-origin path) and
 * carry no user data.
 *
 * Offline shell: the core runs on the owner's laptop, which sleeps. So the
 * app can still open and say so, this worker caches exactly two things:
 * - the app shell (the HTML every /app/ page is), fetched from the network
 *   so a deploy shows up at once. If the network fails, or hasn't answered
 *   within SHELL_WAIT_MS (a sleeping laptop can leave a request hanging),
 *   the cached shell is served instead and the network answer still updates
 *   the cache for next time (#384);
 * - the hashed, immutable static files under /app/_expo/static/ of the
 *   current build, its content-hashed assets under /app/assets/ (the icon
 *   font, images: #381), and the status-bar script the shell loads (#282)
 *   (cleared as a set when a new shell arrives).
 * It never handles API requests (they are outside its scope), non-GET
 * requests or other origins, so no data, token or response body from the
 * API is ever cached.
 */
'use strict';

const SHELL_CACHE = 'shell-v1';
const STATIC_CACHE = 'static-v1';
const KEEP = new Set([SHELL_CACHE, STATIC_CACHE]);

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

// An exported asset named after its content hash (as the core caches it).
const HASHED_ASSET = /\.[0-9a-f]{32}(@\dx)?\.[A-Za-z0-9]+$/;

// How long a page load waits for the network before using the cached shell.
const SHELL_WAIT_MS = 3000;

function scopePath() {
  return new URL(self.registration.scope).pathname;
}

function isShell(response) {
  const type = response.headers.get('content-type') || '';
  return response.ok && response.type === 'basic' && type.startsWith('text/html');
}

// Marks that a newer shell was cached while an older one was on screen:
// that page still loads its own build's files (lazy route chunks), so the
// old files are cleared on the next load the network answers instead.
function staleKey() {
  return new URL('__old-static', self.registration.scope).href;
}

/**
 * The shell for a page load: the network's if it answers within
 * SHELL_WAIT_MS, else the cached one (stale-while-revalidate). Which one is
 * served is decided once, with no await between the check and the claim, so
 * the files it needs are never cleared under it.
 */
function shell(request, event) {
  return (async () => {
    const cache = await caches.open(SHELL_CACHE);
    const key = self.registration.scope;
    const cached = await cache.match(key);
    let served = null; // 'network' or 'cache', set once
    const fresh = (async () => {
      const response = await fetch(request);
      if (!isShell(response)) {
        if (served === null) served = 'network';
        return response;
      }
      const html = await response.clone().text();
      const old = await cache.match(key);
      const changed = !old || (await old.text()) !== html;
      const stale = Boolean(await cache.match(staleKey()));
      if (served === null) served = 'network';
      if (served === 'network') {
        // This build's page loads now: an older build's files can go, as a
        // set, so the cached shell never points at files the cache dropped.
        if (changed || stale) await caches.delete(STATIC_CACHE);
        if (stale) await cache.delete(staleKey());
        if (changed) await cache.put(key, response.clone());
      } else if (changed) {
        // The cached (older) shell is on screen: keep its files for now.
        await cache.put(key, response.clone());
        await cache.put(staleKey(), new Response(''));
      }
      return response;
    })();
    if (!cached) return fresh;
    // The network answer keeps updating the cache after the page is served.
    event.waitUntil(fresh.catch(() => undefined));
    return new Promise((resolve, reject) => {
      const fallback = () => {
        served = 'cache';
        resolve(cached);
      };
      const timer = setTimeout(() => {
        if (served === null) fallback();
      }, SHELL_WAIT_MS);
      fresh.then(
        (response) => {
          clearTimeout(timer);
          if (served !== 'cache') resolve(response);
        },
        (err) => {
          clearTimeout(timer);
          if (served === null) fallback();
          else if (served === 'network') reject(err);
        },
      );
    });
  })();
}

async function staticFile(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok && response.type === 'basic') {
    // One build's files only: the set is cleared when the shell changes.
    await cache.put(request, response.clone());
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
    event.respondWith(shell(request, event));
  } else if (
    url.pathname.startsWith(`${base}_expo/static/`) ||
    (url.pathname.startsWith(`${base}assets/`) && HASHED_ASSET.test(url.pathname)) ||
    // The shell loads it before the first paint (#282): kept with this
    // build's files so the shell still opens when the server is asleep.
    url.pathname === `${base}status-bar.js`
  ) {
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
  // A tagged push (the repeated emergency alert) replaces the previous one
  // with the same tag and alerts again, and stays until it is dealt with.
  const tag = typeof data.tag === 'string' ? data.tag.slice(0, 40) : '';
  const options = {
    body,
    icon: new URL('icon.png', self.registration.scope).href,
    data: { url: appUrl(data.url) },
  };
  if (tag) {
    options.tag = tag;
    options.renotify = true;
    options.requireInteraction = true;
  }
  event.waitUntil(self.registration.showNotification(title, options));
});

// The browser replaced or expired the subscription (renewal). The worker
// has no session, so it only re-subscribes with the same server key; the app
// sends the new subscription to the server the next time it opens (it
// compares the endpoint's hash with the server's).
self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil(
    (async () => {
      if (event.newSubscription) return;
      const old = event.oldSubscription;
      const key = old && old.options && old.options.applicationServerKey;
      if (!key) return;
      try {
        await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      } catch (e) {
        // Permission withdrawn or offline: the app re-subscribes when it opens.
      }
    })(),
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
