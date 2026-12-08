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
 * killed worker leaves the old build whole. Builds are stored one at a time.
 * The previous build's files are kept until the next build replaces it, for
 * tabs still running it; older ones are deleted.
 *
 * Way back: a shell carrying <meta name="sw-reset"> makes the worker delete
 * all its caches and unregister. Use it for any rollback of this file, and
 * only for one deploy: it also drops this browser's Web Push subscription
 * (tied to the registration), and while the tag is served every load
 * registers the worker again and repeats the reset. Remove the tag in the
 * next deploy.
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
      await serially(async () => {
        const html = await cachedShellText();
        if (html !== null && !(await caches.has(staticName(html)))) await storeBuild(html);
      }).catch(() => undefined);
    })(),
  ),
);

// An exported asset named after its content hash (as the core caches it).
const HASHED_ASSET = /\.[0-9a-f]{32}(@\dx)?\.[A-Za-z0-9]+$/;
// A bundle under _expo/static/, named after its content hash.
const HASHED_BUNDLE = /-[0-9a-f]{32}\.[A-Za-z0-9]+$/;

// How long a page load waits for the network before using the cached shell.
const SHELL_WAIT_MS = 3000;
// How long one download of a build file (or the prepare-update shell) may
// wait for the response headers, and then for the body. The entry bundle is
// ~1.1 MB, ~300 KB compressed: about 12 s at 200 kbps, so one 15 s limit for
// both never stored it on a slow link (#407 review). 60 s for the body
// covers ~40 kbps; a body that stalls longer is given up.
const FIRST_BYTE_TIMEOUT_MS = 15000;
const BODY_TIMEOUT_MS = 60000;
// A build naming more files than this is not stored (a runaway scan).
const MAX_BUILD_FILES = 300;
// A shell carrying this tag makes the worker delete its caches and
// unregister: a way back if the worker itself ever misbehaves.
const RESET_TAG = /<meta\s+name=["']sw-reset["']/i;

// All work that writes or deletes caches as a whole (storing a build,
// adopting its shell, reset) runs one job at a time, so a build's cache is
// never deleted while another job is filling it.
let work = Promise.resolve();
function serially(job) {
  const run = work.then(job);
  work = run.catch(() => undefined);
  return run;
}

/** A put that may fail (storage full) without failing the response. */
async function tryPut(cache, request, response) {
  try {
    await cache.put(request, response);
  } catch (e) {
    // Served from the network or another cache this time.
  }
}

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
    pending = timedFetch(url).finally(() => inflight.delete(url));
    inflight.set(url, pending);
  }
  return pending.then((response) => response.clone());
}

/**
 * A fetch that gives up if the headers take over FIRST_BYTE_TIMEOUT_MS, or
 * the body over BODY_TIMEOUT_MS more, so a hung request can't hold the build
 * queue (`serially`). The body is read in full before this returns, and the
 * timer then cleared: a caller may keep the response for minutes (`adopt`
 * stores the shell last) and it must not be aborted then (#484 review). A
 * network failure, or a timeout of either part, is marked `unreachable`,
 * unlike a file the core refused.
 */
async function timedFetch(url, init = {}) {
  const abort = new AbortController();
  const headers = setTimeout(() => abort.abort(), FIRST_BYTE_TIMEOUT_MS);
  let response;
  try {
    response = await fetch(url, { ...init, signal: abort.signal });
  } catch (e) {
    clearTimeout(headers);
    const err = new Error('unreachable');
    err.unreachable = true;
    throw err;
  }
  clearTimeout(headers);
  const body = setTimeout(() => abort.abort(), BODY_TIMEOUT_MS);
  try {
    // Read through a copy: the response keeps its own, now fully arrived.
    await response.clone().arrayBuffer();
  } catch {
    const err = new Error('unreachable');
    err.unreachable = true;
    throw err;
  } finally {
    clearTimeout(body);
  }
  return response;
}

function usable(response) {
  return response.ok && response.type === 'basic';
}

/**
 * Store every file the build with shell `html` needs in its own cache: what
 * the shell names, and what those bundles name in turn (route chunks).
 * Content-hashed files another build already has are copied, not fetched.
 * Throws if any file can't be fetched or stored, and drops the partial
 * cache. A worker stopped mid-store leaves it, and the next store resumes.
 */
async function storeBuild(html) {
  const name = staticName(html);
  const existed = await caches.has(name);
  try {
    await fillBuild(await caches.open(name), html);
  } catch (err) {
    // A partial cache would sit unused (full storage, the cap, a 404):
    // dropped, unless it was there before (a stopped worker's, to resume).
    if (!existed) await caches.delete(name);
    throw err;
  }
}

async function fillBuild(cache, html) {
  const queue = [...namedFiles(html)];
  const seen = new Set(queue);
  while (queue.length) {
    if (seen.size > MAX_BUILD_FILES) throw new Error('build names too many files');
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

/** Delete every cache and unregister (the shell asked: RESET_TAG). */
async function reset() {
  for (const name of await caches.keys()) await caches.delete(name);
  await self.registration.unregister();
}

/**
 * Make `response` (a shell from the network) the cached shell once its
 * build is stored whole. The old build's files are kept until the next
 * build replaces this one; older ones are deleted. One build at a time
 * (`serially`): a second load of the same build finds it cached. Resolves
 * true once the build is the cached one (also when it already was).
 */
function adopt(response) {
  const text = response.clone().text();
  return serially(async () => {
    const html = await text;
    if (RESET_TAG.test(html)) {
      await reset();
      return false;
    }
    const previous = await cachedShellText();
    // Already cached, but its files may not be (a failed migration, or an
    // older worker that cached it): stored again if they aren't.
    if (previous === html && (await caches.has(staticName(html)))) return true;
    await storeBuild(html);
    // Nothing else deletes caches while this runs, but the browser may
    // evict under storage pressure: never cache a shell without its files.
    if (!(await caches.has(staticName(html)))) return false;
    const keep = new Set([staticName(html)]);
    if (previous !== null) keep.add(staticName(previous));
    await (await caches.open(SHELL_CACHE)).put(shellKey(), response.clone());
    for (const name of await caches.keys()) {
      if (name.startsWith(STATIC_PREFIX) && !keep.has(name)) await caches.delete(name);
    }
    return true;
  });
}

// The build each page was served (client id → its cache), so a file without
// a content hash (status-bar.js) comes from that page's own build.
const servedBuild = new Map();
function remember(clientId, html) {
  if (!clientId) return;
  servedBuild.set(clientId, staticName(html));
  if (servedBuild.size > 50) servedBuild.delete(servedBuild.keys().next().value);
}

/**
 * The shell for a page load: the network's if it answers with a shell
 * within SHELL_WAIT_MS, else the cached one. An error page (a tunnel's 502
 * while the laptop sleeps) is not a shell: the cached one is served
 * instead. Which one is served is decided once, when the network answers
 * or the wait ends, whichever is first. Either way a new build from the
 * network is stored in the background and becomes the cached shell once
 * whole.
 */
function shell(request, event) {
  const network = fetch(request);
  // Copied before the page reads the body.
  const copy = network.then((response) => (isShell(response) ? response.clone() : null));
  event.waitUntil(copy.then((r) => (r ? adopt(r) : false)).catch(() => false));
  const clientId = event.resultingClientId;
  const rememberNetwork = () =>
    copy.then((r) => r && r.clone().text()).then((html) => html && remember(clientId, html), () => undefined);
  return (async () => {
    const cached = await (await caches.open(SHELL_CACHE)).match(shellKey());
    if (!cached) {
      void rememberNetwork();
      return network;
    }
    let served = null; // 'network' or 'cache', set once
    return new Promise((resolve, reject) => {
      const fallback = () => {
        served = 'cache';
        const copyForId = cached.clone(); // before the page reads the body
        resolve(cached);
        void copyForId.text().then((html) => remember(clientId, html), () => undefined);
      };
      const timer = setTimeout(() => {
        if (served === null) fallback();
      }, SHELL_WAIT_MS);
      network.then(
        (response) => {
          clearTimeout(timer);
          if (served !== null) return;
          if (!isShell(response)) return fallback();
          served = 'network';
          void rememberNetwork();
          resolve(response);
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

/** A build's cache if it exists (opening one would create it). */
async function existing(name) {
  return name && (await caches.has(name)) ? caches.open(name) : null;
}

/**
 * A build file. First from the cache of the build the page was served,
 * then, for a content-hashed file, from any build's cache, then the
 * network; a file without a hash (status-bar.js) falls back to another
 * build's copy only when the network fails. Bundles are stored with their
 * build (storeBuild). Assets (the icon font, images) are named only at run
 * time, so the ones a page reads are kept with the cached build, copied
 * from an older build's cache if found there.
 */
async function staticFile(request, clientId) {
  const path = new URL(request.url).pathname;
  const current = await cachedShellText();
  const servedName = servedBuild.get(clientId) || (current === null ? null : staticName(current));
  const own = await existing(servedName);
  const hit = own && (await own.match(request));
  if (hit) return hit;
  const home = HASHED_ASSET.test(path) && current !== null ? await existing(staticName(current)) : null;
  if (isImmutable(path)) {
    const cached = await caches.match(request);
    if (cached) {
      if (home) await tryPut(home, request, cached.clone());
      return cached;
    }
  }
  let response;
  try {
    response = await fetchFile(request.url);
  } catch (err) {
    const other = await caches.match(request);
    if (other) return other;
    throw err;
  }
  if (home && usable(response)) await tryPut(home, request, response.clone());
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
    event.respondWith(staticFile(request, event.clientId));
  }
});

/**
 * The page asks before reloading for a new deploy (#407 review): store the
 * deployed build first, so the reload opens it even when the network is
 * too slow to answer in time. Replies on the given port: `{ ready }`.
 */
self.addEventListener('message', (event) => {
  const port = event.ports && event.ports[0];
  // Only the app's own pages ask (same-origin windows this worker serves).
  if (!event.source || event.source.type !== 'window') return;
  if (!port || !event.data || event.data.type !== 'prepare-update') return;
  event.waitUntil(
    (async () => {
      // `unreachable`: try again later. `cannot-store`: the core is there but
      // this build can't be kept (storage, a missing file), so the page
      // reloads anyway rather than stay on the old build.
      let reply;
      try {
        const response = await timedFetch(shellKey(), { cache: 'no-store', credentials: 'omit' });
        if (!isShell(response)) reply = { ready: false, reason: 'unreachable' };
        else reply = (await adopt(response)) ? { ready: true } : { ready: false, reason: 'cannot-store' };
      } catch (e) {
        reply = { ready: false, reason: e && e.unreachable ? 'unreachable' : 'cannot-store' };
      }
      port.postMessage(reply);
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
