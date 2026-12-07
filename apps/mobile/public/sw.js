/* Service worker: Web Push notifications (issue #32) and the offline app
 * shell (issue #145, ADR 0031).
 *
 * Push payloads are fixed by the core (title, body, same-origin path) and
 * carry no user data.
 *
 * Offline shell: the core runs on the owner's laptop, which sleeps. So the
 * app can still open and say so, this worker caches exactly two things:
 * - the app shell (the HTML every /app/ page is). A page load gets the
 *   network's shell if it answers within SHELL_WAIT_MS, else the cached one
 *   (a sleeping laptop can leave a request hanging, #384);
 * - each build's static files: the hashed bundles under /app/_expo/static/
 *   (entry and route chunks), the status-bar script the shell loads (#282),
 *   and content-hashed assets under /app/assets/ (the icon font: #381).
 *
 * A new build is cached as a whole before it replaces the old one (#407
 * review): its files go into a cache of their own (`static-b<build id>`),
 * fetched from what its shell and bundles name, and only once all are
 * stored does its shell become the cached shell. So the cached shell always
 * has every file it needs, and an interrupted download, a closed tab or a
 * killed worker leaves the old build whole. The previous build's files are
 * kept until the next build replaces it, for tabs still running it; older
 * ones are deleted.
 *
 * It never handles API requests (they are outside its scope), non-GET
 * requests or other origins, so no data, token or response body from the
 * API is ever cached.
 */
'use strict';

const SHELL_CACHE = 'shell-v1';
// Each build's files: STATIC_PREFIX + 'b' + build id. 'static-v1' is the
// single cache earlier versions kept; it is read like the others.
const STATIC_PREFIX = 'static-';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) =>
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name !== SHELL_CACHE && !name.startsWith(STATIC_PREFIX)) await caches.delete(name);
      }
      await self.clients.claim();
      // A shell cached by an earlier version has its files in 'static-v1',
      // only those a page read: store its build whole, if it's still served.
      const html = await cachedShellText();
      if (html !== null && !(await caches.has(staticName(html)))) {
        await storeBuild(html).catch(() => undefined);
      }
    })(),
  ),
);

// An exported asset named after its content hash (as the core caches it).
const HASHED_ASSET = /\.[0-9a-f]{32}(@\dx)?\.[A-Za-z0-9]+$/;
// A bundle under _expo/static/, named after its content hash.
const HASHED_BUNDLE = /-[0-9a-f]{32}\.[A-Za-z0-9]+$/;

// How long a page load waits for the network before using the cached shell.
const SHELL_WAIT_MS = 3000;

function scopePath() {
  return new URL(self.registration.scope).pathname;
}

function shellKey() {
  return self.registration.scope;
}

function isShell(response) {
  const type = response.headers.get('content-type') || '';
  return response.ok && response.type === 'basic' && type.startsWith('text/html');
}

/** Whether this worker keeps the file at `pathname` with a build. */
function isStatic(pathname) {
  const base = scopePath();
  return (
    pathname.startsWith(`${base}_expo/static/`) ||
    (pathname.startsWith(`${base}assets/`) && HASHED_ASSET.test(pathname)) ||
    // The shell loads it before the first paint (#282).
    pathname === `${base}status-bar.js`
  );
}

/** A file whose name is its content: any build's copy is the same bytes. */
function isImmutable(pathname) {
  return HASHED_ASSET.test(pathname) || (pathname.includes('/_expo/static/') && HASHED_BUNDLE.test(pathname));
}

/** A short id for a build: FNV-1a of its shell. */
function buildId(html) {
  let h = 0x811c9dc5;
  for (let i = 0; i < html.length; i++) {
    h ^= html.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, '0');
}

function staticName(html) {
  return `${STATIC_PREFIX}b${buildId(html)}`;
}

// Quoted absolute paths in a shell or bundle, e.g. the shell's <script src>
// and the entry bundle's map of route chunks.
const QUOTED_PATH = /["'](\/[^"'\s<>]+)["']/g;

/** The static files `text` names, as absolute URLs. */
function namedFiles(text) {
  const found = new Set();
  const base = scopePath();
  for (const match of text.matchAll(QUOTED_PATH)) {
    // A bundle quotes many strings; only paths inside the app count.
    if (!match[1].startsWith(base)) continue;
    let url;
    try {
      url = new URL(match[1], self.location.origin);
    } catch (e) {
      continue;
    }
    if (url.origin === self.location.origin && isStatic(url.pathname)) found.add(url.href);
  }
  return found;
}

// One network fetch per file at a time, shared by the page and the worker.
const inflight = new Map();
function fetchFile(url) {
  let pending = inflight.get(url);
  if (!pending) {
    pending = fetch(url).finally(() => inflight.delete(url));
    inflight.set(url, pending);
  }
  return pending.then((response) => response.clone());
}

function usable(response) {
  return response.ok && response.type === 'basic';
}

/**
 * Store every file the build with shell `html` needs in its own cache: what
 * the shell names, and what those bundles name in turn (route chunks).
 * Content-hashed files another build already has are copied, not fetched.
 * Throws if any file can't be fetched; what was stored stays for a retry.
 */
async function storeBuild(html) {
  const cache = await caches.open(staticName(html));
  const queue = [...namedFiles(html)];
  const seen = new Set(queue);
  while (queue.length) {
    const url = queue.shift();
    let response = await cache.match(url);
    if (!response) {
      const path = new URL(url).pathname;
      response = isImmutable(path) ? await caches.match(url) : undefined;
      if (!response) response = await fetchFile(url);
      if (!usable(response)) throw new Error(`build file ${response.status}`);
      await cache.put(url, response.clone());
    }
    if (new URL(url).pathname.endsWith('.js')) {
      for (const next of namedFiles(await response.clone().text())) {
        if (!seen.has(next)) {
          seen.add(next);
          queue.push(next);
        }
      }
    }
  }
}

/** The cached shell's text, or null. */
async function cachedShellText() {
  const cached = await (await caches.open(SHELL_CACHE)).match(shellKey());
  return cached ? cached.text() : null;
}

// Builds being stored, by build id, so two loads don't store one twice.
const storing = new Map();

/**
 * Make `response` (a shell from the network) the cached shell once its
 * build is stored whole. The old build's files are kept until the next
 * build replaces this one; older ones are deleted. Resolves true once the
 * build is the cached one (also when it already was).
 */
function adopt(response) {
  return (async () => {
    const html = await response.clone().text();
    const current = await cachedShellText();
    if (current === html) return true;
    const id = buildId(html);
    let job = storing.get(id);
    if (!job) {
      job = (async () => {
        await storeBuild(html);
        const keep = new Set([staticName(html)]);
        const previous = await cachedShellText();
        if (previous !== null) keep.add(staticName(previous));
        await (await caches.open(SHELL_CACHE)).put(shellKey(), response.clone());
        for (const name of await caches.keys()) {
          if (name.startsWith(STATIC_PREFIX) && !keep.has(name)) await caches.delete(name);
        }
        return true;
      })().finally(() => storing.delete(id));
      storing.set(id, job);
    }
    return job;
  })();
}

/**
 * The shell for a page load: the network's if it answers within
 * SHELL_WAIT_MS, else the cached one. Which one is served is decided once,
 * when the network answers or the wait ends, whichever is first. Either
 * way a new build from the network is stored in the background and
 * becomes the cached shell once whole.
 */
function shell(request, event) {
  const network = fetch(request);
  // Copied before the page reads the body.
  const copy = network.then((response) => (isShell(response) ? response.clone() : null));
  event.waitUntil(copy.then((r) => (r ? adopt(r) : false)).catch(() => false));
  return (async () => {
    const cached = await (await caches.open(SHELL_CACHE)).match(shellKey());
    if (!cached) return network;
    let served = null; // 'network' or 'cache', set once
    return new Promise((resolve, reject) => {
      const fallback = () => {
        served = 'cache';
        resolve(cached);
      };
      const timer = setTimeout(() => {
        if (served === null) fallback();
      }, SHELL_WAIT_MS);
      network.then(
        (response) => {
          clearTimeout(timer);
          if (served === null) {
            served = 'network';
            resolve(response);
          }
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

/**
 * A build file: from whichever build's cache has it, else the network.
 * Bundles are stored with their build (storeBuild). Assets (the icon font,
 * images) are named only at run time, so the ones a page reads are kept
 * with the cached build, copied from an older build's cache if found there.
 */
async function staticFile(request) {
  const path = new URL(request.url).pathname;
  const current = await cachedShellText();
  const own = current === null ? null : await caches.open(staticName(current));
  const keep = HASHED_ASSET.test(path) && own !== null;
  if (keep) {
    const hit = await own.match(request);
    if (hit) return hit;
  }
  const cached = await caches.match(request);
  if (cached) {
    if (keep) await own.put(request, cached.clone());
    return cached;
  }
  const response = await fetchFile(request.url);
  if (keep && usable(response)) await own.put(request, response.clone());
  return response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (!url.pathname.startsWith(scopePath())) return; // the API: never touched
  if (request.mode === 'navigate') {
    event.respondWith(shell(request, event));
  } else if (isStatic(url.pathname)) {
    event.respondWith(staticFile(request));
  }
});

/**
 * The page asks before reloading for a new deploy (#407 review): store the
 * deployed build first, so the reload opens it even when the network is
 * too slow to answer in time. Replies on the given port: `{ ready }`.
 */
self.addEventListener('message', (event) => {
  const port = event.ports && event.ports[0];
  if (!port || !event.data || event.data.type !== 'prepare-update') return;
  event.waitUntil(
    (async () => {
      let ready = false;
      try {
        const response = await fetch(shellKey(), { cache: 'no-store', credentials: 'omit' });
        ready = isShell(response) && (await adopt(response));
      } catch (e) {
        ready = false;
      }
      port.postMessage({ ready });
    })(),
  );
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
