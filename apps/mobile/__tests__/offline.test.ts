import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';

import { ApiClient } from '@/api/client';
import { offlineMessage } from '@/offline/OfflineBanner';
import {
  isReachable,
  LAST_CONTACT_KEY,
  lastContact,
  lastSeenText,
  markReachable,
  markUnreachable,
  resetForTests,
  subscribe,
} from '@/offline/status';

// --- the reachability store (#145) -------------------------------------------------

class MemoryStorage {
  private data = new Map<string, string>();
  getItem(k: string) {
    return this.data.get(k) ?? null;
  }
  setItem(k: string, v: string) {
    this.data.set(k, v);
  }
  removeItem(k: string) {
    this.data.delete(k);
  }
  keys() {
    return [...this.data.keys()];
  }
}

const store = new MemoryStorage();
beforeAll(() => {
  Object.defineProperty(globalThis, 'localStorage', { value: store, configurable: true });
});
beforeEach(() => resetForTests());

describe('reachability', () => {
  it('stores only the time of the last answer', () => {
    markReachable(Date.UTC(2026, 11, 5, 14, 5));
    expect(store.keys()).toEqual([LAST_CONTACT_KEY]);
    expect(lastContact()?.getTime()).toBe(Date.UTC(2026, 11, 5, 14, 5));
  });

  it('notifies on change only', () => {
    const seen: boolean[] = [];
    subscribe(() => seen.push(isReachable()));
    markReachable();
    markUnreachable();
    markUnreachable();
    markReachable();
    expect(seen).toEqual([false, true]);
  });

  it('says when it was last seen', () => {
    const now = new Date(2026, 11, 5, 9, 0);
    expect(lastSeenText(null, now)).toBeNull();
    expect(lastSeenText(new Date(2026, 11, 5, 7, 4), now)).toBe('Last seen 07:04');
    expect(lastSeenText(new Date(2026, 11, 4, 22, 40), now)).toBe('Last seen yesterday 22:40');
    expect(lastSeenText(new Date(2026, 11, 2, 22, 40), now)).toBe('Last seen Dec 2, 22:40');
  });

  it('the offline message uses the assistant name and holds no data', () => {
    const now = new Date(2026, 11, 5, 9, 0);
    const text = offlineMessage('Friday', new Date(2026, 11, 4, 23, 1), now, false);
    expect(text).toBe(
      'Friday is offline: the laptop it runs on may be asleep or off. ' +
        'Last seen yesterday 23:01. Nothing is lost; it catches up when the laptop is back.',
    );
    expect(offlineMessage('Friday', null, now, false)).not.toContain('Last seen');
  });
});

describe('ApiClient marks reachability', () => {
  it('a network error marks the core unreachable; any answer marks it back', async () => {
    let fail = true;
    const fetch = jest.fn(async () => {
      if (fail) throw new TypeError('Failed to fetch');
      return { ok: false, status: 503, statusText: 'x', json: async () => ({}) } as Response;
    });
    const api = new ApiClient({ baseUrl: 'https://core.test', token: 't', fetch });
    await expect(api.request('GET', '/auth/me')).rejects.toThrow('Failed to fetch');
    expect(isReachable()).toBe(false);
    expect(lastContact()).toBeNull();
    fail = false;
    // Even an error status means the laptop answered.
    await expect(api.request('GET', '/auth/me')).rejects.toThrow();
    expect(isReachable()).toBe(true);
    expect(lastContact()).not.toBeNull();
  });
});

// --- the service worker (public/sw.js) -----------------------------------------------

type Handler = (event: FakeEvent) => void;
interface FakeEvent {
  request?: FakeRequest;
  data?: unknown;
  ports?: { postMessage: jest.Mock }[];
  respondWith: jest.Mock;
  waitUntil: jest.Mock;
}
interface FakeRequest {
  url: string;
  method: string;
  mode: string;
}
interface FakeResponse {
  ok: boolean;
  status: number;
  type: string;
  headers: { get(name: string): string | null };
  text(): Promise<string>;
  clone(): FakeResponse;
}

const ORIGIN = 'https://laptop.test';
const SCOPE = `${ORIGIN}/app/`;

function respond(text: string, contentType = 'text/javascript', status = 200): FakeResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    type: 'basic',
    headers: { get: (name: string) => (name.toLowerCase() === 'content-type' ? contentType : null) },
    text: async () => text,
    clone() {
      return this;
    },
  };
}

function html(body = '<html>build-1</html>'): FakeResponse {
  return respond(body, 'text/html; charset=utf-8');
}

/** The worker's name for a build's cache (FNV-1a of its shell, as in sw.js). */
function buildCache(shellText: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < shellText.length; i++) {
    h ^= shellText.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return `static-b${h.toString(16).padStart(8, '0')}`;
}

function loadWorker(network: (r: FakeRequest) => Promise<unknown>) {
  const handlers: Record<string, Handler> = {};
  const caches = new Map<string, Map<string, unknown>>();
  const keyOf = (k: unknown) => (typeof k === 'string' ? k : (k as FakeRequest).url);
  const cacheApi = {
    open: async (name: string) => {
      if (!caches.has(name)) caches.set(name, new Map());
      const c = caches.get(name)!;
      return {
        put: async (k: unknown, v: unknown) => void c.set(keyOf(k), v),
        match: async (k: unknown) => c.get(keyOf(k)),
        keys: async () => [...c.keys()].map((url) => ({ url })),
        delete: async (k: unknown) => c.delete(keyOf(k)),
      };
    },
    match: async (k: unknown) => {
      for (const c of caches.values()) if (c.has(keyOf(k))) return c.get(keyOf(k));
      return undefined;
    },
    has: async (n: string) => caches.has(n),
    keys: async () => [...caches.keys()],
    delete: async (n: string) => caches.delete(n),
  };
  const self = {
    addEventListener: (type: string, fn: Handler) => (handlers[type] = fn),
    registration: { scope: SCOPE },
    location: { origin: ORIGIN },
    skipWaiting: () => undefined,
    clients: { claim: async () => undefined },
  };
  const code = readFileSync(join(__dirname, '..', 'public', 'sw.js'), 'utf8');
  // The worker fetches by URL (build files) or by request (navigations).
  const fetchFn = (input: unknown) =>
    network(typeof input === 'string' ? { url: input, method: 'GET', mode: 'cors' } : (input as FakeRequest));
  // Timers from the test's global, so jest's fake timers drive the worker's.
  const timers = {
    setTimeout: (fn: () => void, ms: number) => setTimeout(fn, ms),
    clearTimeout: (t: ReturnType<typeof setTimeout>) => clearTimeout(t),
  };
  vm.runInNewContext(code, { self, caches: cacheApi, fetch: fetchFn, URL, ...timers });
  return { handlers, caches };
}

function fire(handlers: Record<string, Handler>, url: string, method = 'GET', mode = 'cors') {
  const event: FakeEvent = { request: { url, method, mode }, respondWith: jest.fn(), waitUntil: jest.fn() };
  handlers.fetch!(event);
  return event;
}

const hex = (n: number) => String(n).repeat(32).slice(0, 32);
const entryOf = (n: number) => `${ORIGIN}/app/_expo/static/js/web/entry-${hex(n)}.js`;
const chunkOf = (n: number) => `${ORIGIN}/app/_expo/static/js/web/settings-${hex(n)}.js`;
const STATUS_BAR = `${ORIGIN}/app/status-bar.js`;
const FONT = `${ORIGIN}/app/assets/node_modules/@expo/vector-icons/Fonts/Ionicons.b4eb097d35f44ed943676fd56f6bdc51.ttf`;

/** A core serving one build at a time: build `n` is a shell, an entry
 * bundle that names a route chunk (as the real entry's chunk map does),
 * the chunk, and the status-bar script. */
function core() {
  const files = new Map<string, FakeResponse>();
  let shellText = '';
  let hold = false;
  let release: () => void = () => undefined;
  let offline = false;
  const broken = new Set<string>();
  const deploy = (n: number, chunk = chunkOf(n)) => {
    shellText =
      `<html><script src="/app/status-bar.js"></script>` +
      `<script src="${new URL(entryOf(n)).pathname}" defer></script>build-${n}</html>`;
    files.set(entryOf(n), respond(`var chunks={"771":"${new URL(chunk).pathname}"};`));
    files.set(chunk, respond(`console.log("settings ${n}")`));
    files.set(STATUS_BAR, respond(`/* status bar ${n} */`));
    files.set(FONT, respond('font-bytes', 'font/ttf'));
    return shellText;
  };
  const net = jest.fn(async (r: FakeRequest) => {
    if (offline) throw new TypeError('offline');
    if (r.mode === 'navigate' || r.url === SCOPE) {
      if (hold) await new Promise<void>((resolve) => (release = resolve));
      return html(shellText);
    }
    if (broken.has(r.url)) throw new TypeError('connection lost');
    return files.get(r.url) ?? respond('', 'text/plain', 404);
  });
  const worker = loadWorker(net);
  const load = () => fire(worker.handlers, SCOPE, 'GET', 'navigate');
  /** A page load, and the background work it started. */
  const open = async () => {
    const event = load();
    const page = (await event.respondWith.mock.calls[0][0]) as FakeResponse;
    await event.waitUntil.mock.calls[0][0];
    return page.text();
  };
  const get = async (url: string) => (await fire(worker.handlers, url).respondWith.mock.calls[0][0]) as FakeResponse;
  const cachedShell = async () => {
    const s = worker.caches.get('shell-v1')?.get(SCOPE) as FakeResponse | undefined;
    return s ? s.text() : null;
  };
  const buildCaches = () => [...worker.caches.keys()].filter((n) => n.startsWith('static-'));
  return {
    ...worker,
    net,
    deploy,
    load,
    open,
    get,
    cachedShell,
    buildCaches,
    slow: () => (hold = true),
    fast: () => (hold = false),
    release: () => release(),
    offline: (on = true) => (offline = on),
    breakFile: (url: string) => broken.add(url),
    fixFile: (url: string) => broken.delete(url),
  };
}

async function settle() {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

describe('service worker offline shell', () => {
  afterEach(() => jest.useRealTimers());

  it('never handles API calls, writes or other origins', () => {
    const net = jest.fn();
    const { handlers } = loadWorker(net);
    for (const [url, method, mode] of [
      ['https://laptop.test/auth/me', 'GET', 'cors'],
      ['https://laptop.test/tasks', 'GET', 'navigate'],
      ['https://laptop.test/app/', 'POST', 'navigate'],
      ['https://evil.test/app/', 'GET', 'navigate'],
      ['https://laptop.test/app/', 'GET', 'cors'], // the version check (#76)
      ['https://laptop.test/app/icon.png', 'GET', 'cors'], // not a build file
      ['https://laptop.test/app/assets/plain.ttf', 'GET', 'cors'], // no content hash
    ] as const) {
      expect(fire(handlers, url, method, mode).respondWith).not.toHaveBeenCalled();
    }
    expect(net).not.toHaveBeenCalled();
  });

  it('caches the shell with every file of its build, and opens offline', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await expect(c.open()).resolves.toBe(b1);
    await expect(c.cachedShell()).resolves.toBe(b1);
    // The shell's scripts and the route chunk the entry names, without the
    // page having asked for the chunk.
    const files = c.caches.get(buildCache(b1))!;
    expect([...files.keys()].sort()).toEqual([chunkOf(1), entryOf(1), STATUS_BAR].sort());
    c.offline();
    await expect(c.open()).resolves.toBe(b1);
    await expect((await c.get(entryOf(1))).text()).resolves.toContain('settings-');
    await expect((await c.get(chunkOf(1))).text()).resolves.toBe('console.log("settings 1")');
    await expect((await c.get(STATUS_BAR)).text()).resolves.toBe('/* status bar 1 */');
  });

  it('does not cache a non-HTML or failed shell response', async () => {
    const json = respond('{}', 'application/json');
    const { handlers, caches } = loadWorker(async () => json);
    const event = fire(handlers, SCOPE, 'GET', 'navigate');
    await event.respondWith.mock.calls[0][0];
    await event.waitUntil.mock.calls[0][0];
    expect(caches.get('shell-v1')?.size ?? 0).toBe(0);
  });

  it('offline after an interrupted download of a new build: the old build still opens (#407 review)', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await c.open();
    const b2 = c.deploy(2);
    c.breakFile(chunkOf(2)); // the tab closes or the network drops mid-download
    // On time: the page gets build 2 from the network ...
    await expect(c.open()).resolves.toBe(b2);
    // ... but the cached shell stays build 1, whose files are all still there.
    await expect(c.cachedShell()).resolves.toBe(b1);
    c.offline();
    await expect(c.open()).resolves.toBe(b1);
    await expect((await c.get(entryOf(1))).text()).resolves.toContain(new URL(chunkOf(1)).pathname);
    await expect((await c.get(chunkOf(1))).text()).resolves.toBe('console.log("settings 1")');
    // Back online: the next load stores build 2 whole and it takes over.
    c.offline(false);
    c.fixFile(chunkOf(2));
    await c.open();
    await expect(c.cachedShell()).resolves.toBe(b2);
    c.offline();
    await expect(c.open()).resolves.toBe(b2);
    await expect((await c.get(chunkOf(2))).text()).resolves.toBe('console.log("settings 2")');
  });

  it('keeps the previous build for tabs still on it, and deletes older ones', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await c.open();
    const b2 = c.deploy(2);
    await c.open();
    expect(c.buildCaches().sort()).toEqual([buildCache(b1), buildCache(b2)].sort());
    const b3 = c.deploy(3);
    await c.open();
    expect(c.buildCaches().sort()).toEqual([buildCache(b2), buildCache(b3)].sort());
    // A tab still on build 2 can load its route chunk offline.
    c.offline();
    await expect((await c.get(chunkOf(2))).text()).resolves.toBe('console.log("settings 2")');
  });

  it('skips quoted strings in a bundle that are not app paths', async () => {
    const c = core();
    const b1 = c.deploy(1);
    // Real bundles quote many strings: other paths, and some no URL parser takes.
    const entry = `var chunks={"771":"${new URL(chunkOf(1)).pathname}"};var x="//";var y="//cdn";var z="/api/me";`;
    c.net.mockImplementation(async (r: FakeRequest) =>
      r.mode === 'navigate' ? html(b1) : r.url === entryOf(1) ? respond(entry) : respond(r.url === chunkOf(1) ? 'chunk' : 'x'),
    );
    await c.open();
    await expect(c.cachedShell()).resolves.toBe(b1);
    expect(c.caches.get(buildCache(b1))!.has(chunkOf(1))).toBe(true);
  });

  it('copies a content-hashed file another build has instead of fetching it', async () => {
    const c = core();
    c.deploy(1);
    await c.open();
    const b2 = c.deploy(2, chunkOf(1)); // build 2 reuses build 1's chunk
    c.net.mockClear();
    await c.open();
    expect(c.net.mock.calls.map(([r]) => r.url)).not.toContain(chunkOf(1));
    expect(c.caches.get(buildCache(b2))!.has(chunkOf(1))).toBe(true);
    // The status-bar script has no hash in its name: always fetched.
    expect(c.net.mock.calls.map(([r]) => r.url)).toContain(STATUS_BAR);
  });

  it('keeps the icon font a page reads with the cached build, across builds (#381)', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await c.open();
    await c.get(FONT);
    expect(c.caches.get(buildCache(b1))!.has(FONT)).toBe(true);
    const b2 = c.deploy(2);
    await c.open();
    // Read once under build 2: copied from build 1's cache, not fetched.
    c.net.mockClear();
    await c.get(FONT);
    expect(c.net).not.toHaveBeenCalled();
    expect(c.caches.get(buildCache(b2))!.has(FONT)).toBe(true);
    // Build 1's cache can go; the font still shows offline.
    c.deploy(3);
    await c.open();
    c.offline();
    await expect((await c.get(FONT)).text()).resolves.toBe('font-bytes');
  });

  it('caches a build file only when it is usable', async () => {
    const c = core();
    const b1 = c.deploy(1);
    c.breakFile(entryOf(1));
    await c.open();
    // An incomplete build is never cached, nor its shell.
    await expect(c.cachedShell()).resolves.toBeNull();
    const missing = `${ORIGIN}/app/_expo/static/js/web/gone-${hex(9)}.js`;
    expect((await c.get(missing)).status).toBe(404);
    expect(c.caches.get(buildCache(b1))?.has(missing) ?? false).toBe(false);
  });

  describe('a slow network on load (#384)', () => {
    /** A load the network answers after the wait: the cached shell is served. */
    async function slowOpen(c: ReturnType<typeof core>) {
      c.slow();
      const event = c.load();
      const served = event.respondWith.mock.calls[0][0] as Promise<FakeResponse>;
      await settle();
      jest.advanceTimersByTime(3000);
      const page = await served;
      c.release();
      c.fast();
      await event.waitUntil.mock.calls[0][0];
      return page.text();
    }

    it('serves the cached shell after the wait, not before', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.slow();
      c.deploy(2);
      const served = c.load().respondWith.mock.calls[0][0] as Promise<FakeResponse>;
      await settle();
      jest.advanceTimersByTime(2999);
      let done = false;
      void served.then(() => (done = true));
      await settle();
      expect(done).toBe(false); // still waiting for the network
      jest.advanceTimersByTime(1);
      await expect((await served).text()).resolves.toBe(b1);
      c.release();
    });

    it('a late new build is stored whole in the background, then opens next time, offline too', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      const b2 = c.deploy(2);
      await expect(slowOpen(c)).resolves.toBe(b1);
      await expect(c.cachedShell()).resolves.toBe(b2);
      jest.useRealTimers();
      c.offline();
      await expect(c.open()).resolves.toBe(b2);
      await expect((await c.get(chunkOf(2))).text()).resolves.toBe('console.log("settings 2")');
    });

    it('a late new build whose files fail leaves build 1 whole', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.deploy(2);
      c.breakFile(entryOf(2));
      await slowOpen(c);
      await expect(c.cachedShell()).resolves.toBe(b1);
      jest.useRealTimers();
      c.offline();
      await expect(c.open()).resolves.toBe(b1);
      await expect((await c.get(chunkOf(1))).text()).resolves.toBe('console.log("settings 1")');
    });

    it('a network that answers in time wins', async () => {
      const c = core();
      c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.slow();
      const b2 = c.deploy(2);
      const event = c.load();
      await settle();
      jest.advanceTimersByTime(2000);
      c.release();
      await expect(((await event.respondWith.mock.calls[0][0]) as FakeResponse).text()).resolves.toBe(b2);
      c.fast();
      await event.waitUntil.mock.calls[0][0];
      await expect(c.cachedShell()).resolves.toBe(b2);
    });

    it('offline: the cached shell at once, without waiting', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.offline();
      await expect(((await c.load().respondWith.mock.calls[0][0]) as FakeResponse).text()).resolves.toBe(b1);
    });

    it('with nothing cached it waits for the network', async () => {
      jest.useFakeTimers();
      const c = core();
      const b1 = c.deploy(1);
      c.slow();
      const served = c.load().respondWith.mock.calls[0][0] as Promise<FakeResponse>;
      await settle();
      jest.advanceTimersByTime(10_000);
      let done = false;
      void served.then(() => (done = true));
      await settle();
      expect(done).toBe(false);
      c.release();
      await expect((await served).text()).resolves.toBe(b1);
    });
  });

  describe('the page asks before reloading into a new deploy (#407 review)', () => {
    function ask(c: ReturnType<typeof core>, data: unknown = { type: 'prepare-update' }, withPort = true) {
      const port = { postMessage: jest.fn() };
      const event: FakeEvent = {
        data,
        ports: withPort ? [port] : [],
        respondWith: jest.fn(),
        waitUntil: jest.fn(),
      };
      c.handlers.message!(event);
      return { event, port };
    }

    it('stores the deployed build whole, then says it is ready', async () => {
      const c = core();
      c.deploy(1);
      await c.open();
      const b2 = c.deploy(2);
      const { event, port } = ask(c);
      await event.waitUntil.mock.calls[0][0];
      expect(port.postMessage).toHaveBeenCalledWith({ ready: true });
      await expect(c.cachedShell()).resolves.toBe(b2);
      expect(c.caches.get(buildCache(b2))!.has(chunkOf(2))).toBe(true);
    });

    it('says not ready when a file fails or the core is away', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      c.deploy(2);
      c.breakFile(chunkOf(2));
      const first = ask(c);
      await first.event.waitUntil.mock.calls[0][0];
      expect(first.port.postMessage).toHaveBeenCalledWith({ ready: false });
      c.offline();
      const second = ask(c);
      await second.event.waitUntil.mock.calls[0][0];
      expect(second.port.postMessage).toHaveBeenCalledWith({ ready: false });
      await expect(c.cachedShell()).resolves.toBe(b1);
    });

    it('ignores other messages', () => {
      const c = core();
      expect(ask(c, { type: 'other' }).event.waitUntil).not.toHaveBeenCalled();
      expect(ask(c, { type: 'prepare-update' }, false).event.waitUntil).not.toHaveBeenCalled();
      expect(c.net).not.toHaveBeenCalled();
    });
  });

  it('on update, stores the build of a shell an earlier version cached', async () => {
    const c = core();
    const b1 = c.deploy(1);
    // As the previous worker left it: the shell, and one file in static-v1.
    c.caches.set('shell-v1', new Map([[SCOPE, html(b1)]]));
    const entry = respond(`var chunks={"771":"${new URL(chunkOf(1)).pathname}"};`);
    c.caches.set('static-v1', new Map([[entryOf(1), entry]]));
    c.caches.set('stale-cache', new Map());
    const event: FakeEvent = { respondWith: jest.fn(), waitUntil: jest.fn() };
    c.handlers.activate!(event);
    await event.waitUntil.mock.calls[0][0];
    expect(c.caches.has('stale-cache')).toBe(false);
    expect([...c.caches.get(buildCache(b1))!.keys()].sort()).toEqual([chunkOf(1), entryOf(1), STATUS_BAR].sort());
  });
});
