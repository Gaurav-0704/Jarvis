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
  source?: { type: string };
  clientId?: string;
  resultingClientId?: string;
  ports?: { postMessage: jest.Mock }[];
  respondWith: jest.Mock;
  waitUntil: jest.Mock;
}
interface FakeRequest {
  url: string;
  method: string;
  mode: string;
  signal?: AbortSignal;
}
interface FakeResponse {
  ok: boolean;
  status: number;
  type: string;
  headers: { get(name: string): string | null };
  text(): Promise<string>;
  arrayBuffer(): Promise<ArrayBuffer>;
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
    arrayBuffer: async () => new TextEncoder().encode(text).buffer as ArrayBuffer,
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

interface WorkerOptions {
  /** Caches left by an earlier run of the worker (a restart). */
  caches?: Map<string, Map<string, unknown>>;
  /** Make cache writes fail, as when storage is full. */
  full?: () => boolean;
}

function loadWorker(network: (r: FakeRequest) => Promise<unknown>, opts: WorkerOptions = {}) {
  const handlers: Record<string, Handler> = {};
  const caches = opts.caches ?? new Map<string, Map<string, unknown>>();
  const unregister = jest.fn(async () => true);
  const keyOf = (k: unknown) => (typeof k === 'string' ? k : (k as FakeRequest).url);
  const cacheApi = {
    open: async (name: string) => {
      if (!caches.has(name)) caches.set(name, new Map());
      const c = caches.get(name)!;
      return {
        put: async (k: unknown, v: unknown) => {
          if (opts.full?.()) throw new DOMException('full', 'QuotaExceededError');
          c.set(keyOf(k), v);
        },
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
    registration: { scope: SCOPE, unregister },
    location: { origin: ORIGIN },
    skipWaiting: () => undefined,
    clients: { claim: async () => undefined },
  };
  const code = readFileSync(join(__dirname, '..', 'public', 'sw.js'), 'utf8');
  // The worker fetches by URL (build files) or by request (navigations).
  const fetchFn = (input: unknown, init?: { signal?: AbortSignal }) =>
    network({
      ...(typeof input === 'string' ? { url: input, method: 'GET', mode: 'cors' } : (input as FakeRequest)),
      signal: init?.signal,
    });
  // Timers from the test's global, so jest's fake timers drive the worker's.
  // Unref'd: a download timeout left running doesn't hold jest open.
  const timers = {
    setTimeout: (fn: () => void, ms: number) => {
      const t = setTimeout(fn, ms);
      (t as { unref?: () => void }).unref?.();
      return t;
    },
    clearTimeout: (t: ReturnType<typeof setTimeout>) => clearTimeout(t),
  };
  vm.runInNewContext(code, { self, caches: cacheApi, fetch: fetchFn, URL, AbortController, ...timers });
  return { handlers, caches, unregister };
}

function fire(
  handlers: Record<string, Handler>,
  url: string,
  method = 'GET',
  mode = 'cors',
  ids: { clientId?: string; resultingClientId?: string } = {},
) {
  const event: FakeEvent = { request: { url, method, mode }, respondWith: jest.fn(), waitUntil: jest.fn(), ...ids };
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
function core(opts: WorkerOptions = {}) {
  const files = new Map<string, FakeResponse>();
  let shellText = '';
  let hold = false;
  let release: () => void = () => undefined;
  let offline = false;
  let gateway = false;
  const broken = new Set<string>();
  const hung = new Set<string>();
  /** Files whose headers come at once and whose body takes this many ms. */
  const slowBodies = new Map<string, number>();
  const held = new Map<string, Promise<void>>();
  const deploy = (n: number, chunk = chunkOf(n), extra = '') => {
    shellText =
      `<html>${extra}<script src="/app/status-bar.js"></script>` +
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
      // The tunnel in front of a sleeping laptop answers at once, with an error page.
      if (gateway) return respond('<html>Bad gateway</html>', 'text/html', 502);
      return html(shellText);
    }
    await held.get(r.url);
    if (hung.has(r.url)) {
      // No answer, ever: only the worker's own timeout ends it.
      await new Promise((_, reject) =>
        r.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))),
      );
    }
    if (broken.has(r.url)) throw new TypeError('connection lost');
    const file = files.get(r.url) ?? respond('', 'text/plain', 404);
    const ms = slowBodies.get(r.url);
    if (ms === undefined) return file;
    const body = file.text().then(
      (text) =>
        new Promise<string>((resolve, reject) => {
          setTimeout(() => resolve(text), ms);
          r.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        }),
    );
    body.catch(() => undefined);
    const slow: FakeResponse = {
      ...file,
      text: () => body,
      arrayBuffer: () => body.then((t) => new TextEncoder().encode(t).buffer as ArrayBuffer),
      clone: () => slow,
    };
    return slow;
  });
  const worker = loadWorker(net, opts);
  const load = (clientId?: string) => fire(worker.handlers, SCOPE, 'GET', 'navigate', { resultingClientId: clientId });
  /** A page load, and the background work it started. */
  const open = async (clientId?: string) => {
    const event = load(clientId);
    const page = (await event.respondWith.mock.calls[0][0]) as FakeResponse;
    await event.waitUntil.mock.calls[0][0];
    return page.text();
  };
  const get = async (url: string, clientId?: string) =>
    (await fire(worker.handlers, url, 'GET', 'cors', { clientId }).respondWith.mock.calls[0][0]) as FakeResponse;
  const cachedShell = async () => {
    const s = worker.caches.get('shell-v1')?.get(SCOPE) as FakeResponse | undefined;
    return s ? s.text() : null;
  };
  const buildCaches = () => [...worker.caches.keys()].filter((n) => n.startsWith('static-'));
  /** Hold a file's download until the returned function is called. */
  const holdFile = (url: string) => {
    let go: () => void = () => undefined;
    held.set(url, new Promise<void>((resolve) => (go = resolve)));
    return () => {
      held.delete(url);
      go();
    };
  };
  return {
    ...worker,
    net,
    deploy,
    load,
    open,
    get,
    cachedShell,
    buildCaches,
    holdFile,
    slow: () => (hold = true),
    fast: () => (hold = false),
    release: () => release(),
    offline: (on = true) => (offline = on),
    gateway: (on = true) => (gateway = on),
    breakFile: (url: string) => broken.add(url),
    fixFile: (url: string) => broken.delete(url),
    /** The core no longer has this file (a 404). */
    dropFile: (url: string) => files.delete(url),
    hang: (url: string) => hung.add(url),
    unhang: (url: string) => hung.delete(url),
    /** Headers at once, the body after `ms` (a slow link). */
    slowBody: (url: string, ms: number) => slowBodies.set(url, ms),
  };
}

async function settle() {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

/** Let the worker run until `done()` holds (it awaits fake caches). */
async function until(done: () => boolean) {
  for (let i = 0; i < 50 && !done(); i++) await settle();
  expect(done()).toBe(true);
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
    // An incomplete build is never cached, nor its shell, nor what was stored of it.
    await expect(c.cachedShell()).resolves.toBeNull();
    expect(c.buildCaches()).toEqual([]);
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
    function ask(
      c: ReturnType<typeof core>,
      data: unknown = { type: 'prepare-update' },
      withPort = true,
      source: { type: string } | null = { type: 'window' },
    ) {
      const port = { postMessage: jest.fn() };
      const event: FakeEvent = {
        data,
        source: source ?? undefined,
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

    it("says it can't store a build the core serves without a file, and drops what it stored", async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      const b2 = c.deploy(2);
      c.dropFile(chunkOf(2));
      const { event, port } = ask(c);
      await event.waitUntil.mock.calls[0][0];
      // The core answered: the page reloads from the network (appVersion.ts).
      expect(port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'cannot-store' });
      await expect(c.cachedShell()).resolves.toBe(b1);
      expect(c.buildCaches()).toEqual([buildCache(b1)]);
      expect(c.caches.has(buildCache(b2))).toBe(false);
    });

    it('says unreachable when the core is away or the download drops', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      c.deploy(2);
      c.breakFile(chunkOf(2));
      const first = ask(c);
      await first.event.waitUntil.mock.calls[0][0];
      expect(first.port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'unreachable' });
      c.offline();
      const second = ask(c);
      await second.event.waitUntil.mock.calls[0][0];
      expect(second.port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'unreachable' });
      c.offline(false);
      c.gateway();
      const third = ask(c);
      await third.event.waitUntil.mock.calls[0][0];
      expect(third.port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'unreachable' });
      await expect(c.cachedShell()).resolves.toBe(b1);
    });

    it('a download that hangs is given up, and the reply still comes', async () => {
      const c = core();
      c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.deploy(2);
      c.hang(chunkOf(2));
      const { event, port } = ask(c);
      await until(() => c.net.mock.calls.some(([r]) => r.url === chunkOf(2)));
      jest.advanceTimersByTime(15_000);
      await event.waitUntil.mock.calls[0][0];
      expect(port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'unreachable' });
    });

    it('a slow body is waited for past the header limit, and the build is stored (#407 review)', async () => {
      const c = core();
      c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      const b2 = c.deploy(2);
      c.slowBody(entryOf(2), 40_000); // ~300 KB at ~60 kbps
      const { event, port } = ask(c);
      await until(() => c.net.mock.calls.some(([r]) => r.url === entryOf(2)));
      for (let t = 0; t < 40; t++) {
        jest.advanceTimersByTime(1_000);
        await settle();
      }
      await event.waitUntil.mock.calls[0][0];
      expect(port.postMessage).toHaveBeenCalledWith({ ready: true });
      await expect(c.cachedShell()).resolves.toBe(b2);
    });

    it('a build that takes over a minute to store still keeps its shell, never aborted (#484 review)', async () => {
      const c = core();
      c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      const b2 = c.deploy(2);
      c.slowBody(entryOf(2), 40_000);
      c.slowBody(chunkOf(2), 40_000); // stored one after the other: ~80 s
      const { event, port } = ask(c);
      await until(() => c.net.mock.calls.some(([r]) => r.url === entryOf(2)));
      for (let t = 0; t < 90; t++) {
        jest.advanceTimersByTime(1_000);
        await settle();
      }
      await event.waitUntil.mock.calls[0][0];
      expect(port.postMessage).toHaveBeenCalledWith({ ready: true });
      await expect(c.cachedShell()).resolves.toBe(b2);
      const shell = c.net.mock.calls.map(([r]) => r).filter((r) => r.url === SCOPE);
      expect(shell.length).toBeGreaterThan(0);
      expect(shell.every((r) => !r.signal?.aborted)).toBe(true);
    });

    it('a body that stalls past its own limit is given up, and the old build stays', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      jest.useFakeTimers();
      c.deploy(2);
      c.slowBody(entryOf(2), 10 * 60_000); // never in time
      const { event, port } = ask(c);
      await until(() => c.net.mock.calls.some(([r]) => r.url === entryOf(2)));
      jest.advanceTimersByTime(59_000);
      await settle();
      expect(port.postMessage).not.toHaveBeenCalled(); // still waiting on the body
      jest.advanceTimersByTime(1_000);
      await event.waitUntil.mock.calls[0][0];
      // The core is there but the link isn't: try again later, don't reload.
      expect(port.postMessage).toHaveBeenCalledWith({ ready: false, reason: 'unreachable' });
      await expect(c.cachedShell()).resolves.toBe(b1);
    });

    it('ignores other messages', () => {
      const c = core();
      expect(ask(c, { type: 'other' }).event.waitUntil).not.toHaveBeenCalled();
      expect(ask(c, { type: 'prepare-update' }, false).event.waitUntil).not.toHaveBeenCalled();
      // Only a page asks: not another worker, nor a message without a sender.
      expect(ask(c, { type: 'prepare-update' }, true, { type: 'worker' }).event.waitUntil).not.toHaveBeenCalled();
      expect(ask(c, { type: 'prepare-update' }, true, null).event.waitUntil).not.toHaveBeenCalled();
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
  describe('one build is stored at a time (#407 review, round 3)', () => {
    it('a build deployed while another is still storing never caches a shell without its files', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      // Build 2 stores slowly ...
      const b2 = c.deploy(2);
      const go2 = c.holdFile(chunkOf(2));
      const load2 = c.load();
      await load2.respondWith.mock.calls[0][0];
      await settle();
      // ... and build 3 is deployed and loaded meanwhile.
      const b3 = c.deploy(3);
      const load3 = c.load();
      await load3.respondWith.mock.calls[0][0];
      await settle();
      expect(c.caches.has(buildCache(b3))).toBe(false); // waiting its turn
      await expect(c.cachedShell()).resolves.toBe(b1);
      go2();
      await load2.waitUntil.mock.calls[0][0];
      await load3.waitUntil.mock.calls[0][0];
      // In arrival order: 2, then 3. Build 3 is whole; 2 is kept as the previous build.
      await expect(c.cachedShell()).resolves.toBe(b3);
      expect(c.buildCaches().sort()).toEqual([buildCache(b2), buildCache(b3)].sort());
      expect([...c.caches.get(buildCache(b3))!.keys()].sort()).toEqual([chunkOf(3), entryOf(3), STATUS_BAR].sort());
      c.offline();
      await expect(c.open()).resolves.toBe(b3);
      await expect((await c.get(chunkOf(3))).text()).resolves.toBe('console.log("settings 3")');
    });

    it('a worker restarted mid-store picks up the files already stored', async () => {
      const first = core();
      const b1 = first.deploy(1);
      await first.open();
      first.deploy(2);
      first.holdFile(chunkOf(2)); // the worker is stopped mid-download: never released
      const load = first.load();
      await load.respondWith.mock.calls[0][0];
      await until(() => first.net.mock.calls.some(([r]) => r.url === chunkOf(2)));
      await expect(first.cachedShell()).resolves.toBe(b1);
      // A new worker over the same caches, with nothing in memory.
      const again = core({ caches: first.caches });
      again.deploy(1);
      const b2 = again.deploy(2);
      await again.open();
      await expect(again.cachedShell()).resolves.toBe(b2);
      const fetched = again.net.mock.calls.map(([r]) => r.url);
      expect(fetched).toContain(chunkOf(2));
      expect(fetched).not.toContain(entryOf(2)); // already stored before the restart
    });

    it('activation during a store waits its turn and deletes nothing in use', async () => {
      const c = core();
      const b1 = c.deploy(1);
      await c.open();
      const b2 = c.deploy(2);
      const go = c.holdFile(chunkOf(2));
      const load = c.load();
      await load.respondWith.mock.calls[0][0];
      await settle();
      const activate: FakeEvent = { respondWith: jest.fn(), waitUntil: jest.fn() };
      c.handlers.activate!(activate);
      go();
      await load.waitUntil.mock.calls[0][0];
      await activate.waitUntil.mock.calls[0][0];
      await expect(c.cachedShell()).resolves.toBe(b2);
      expect(c.buildCaches().sort()).toEqual([buildCache(b1), buildCache(b2)].sort());
    });
  });

  it('with storage full: files still come, and the cached build stays as it was', async () => {
    let full = false;
    const c = core({ full: () => full });
    const b1 = c.deploy(1);
    await c.open();
    full = true;
    // A font the cache can't take is still served.
    await expect((await c.get(FONT)).text()).resolves.toBe('font-bytes');
    // A new build can't be stored: the page gets it, the cache keeps build 1.
    const b2 = c.deploy(2);
    await expect(c.open()).resolves.toBe(b2);
    await expect(c.cachedShell()).resolves.toBe(b1);
    // Nothing of build 2 is left taking space.
    expect(c.buildCaches()).toEqual([buildCache(b1)]);
  });

  it('an error page from the network is not served over the cached shell', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await c.open();
    c.gateway();
    jest.useFakeTimers();
    // At once, without waiting for the timeout.
    const page = (await c.load().respondWith.mock.calls[0][0]) as FakeResponse;
    await expect(page.text()).resolves.toBe(b1);
  });

  it('with nothing cached, the network answer is served as it is', async () => {
    const c = core();
    c.deploy(1);
    c.gateway();
    const page = (await c.load().respondWith.mock.calls[0][0]) as FakeResponse;
    expect(page.status).toBe(502);
  });

  it("a file without a content hash comes from the page's own build", async () => {
    const c = core();
    c.deploy(1);
    await c.open('tab-1');
    c.deploy(2);
    await c.open('tab-2');
    // Both builds hold a status-bar.js; each page gets its own.
    c.offline();
    await expect((await c.get(STATUS_BAR, 'tab-2')).text()).resolves.toBe('/* status bar 2 */');
    await expect((await c.get(STATUS_BAR, 'tab-1')).text()).resolves.toBe('/* status bar 1 */');
  });

  it('a build naming more than 300 files is not stored', async () => {
    const shellText = '<html><script src="/app/_expo/static/js/web/entry-' + hex(1) + '.js"></script></html>';
    const many = Array.from({ length: 301 }, (_, i) => `"/app/_expo/static/js/web/c${i}-${hex(2)}.js"`).join(',');
    const net = jest.fn(async (r: FakeRequest) =>
      r.mode === 'navigate' ? html(shellText) : respond(r.url === entryOf(1) ? `var m=[${many}];` : 'x'),
    );
    const { handlers, caches } = loadWorker(net);
    const event = fire(handlers, SCOPE, 'GET', 'navigate');
    await event.respondWith.mock.calls[0][0];
    await event.waitUntil.mock.calls[0][0];
    expect(caches.get('shell-v1')?.size ?? 0).toBe(0);
    expect(net.mock.calls.length).toBeLessThan(310);
  });

  it('a shell with the reset tag clears every cache and unregisters the worker', async () => {
    const c = core();
    c.deploy(1);
    await c.open();
    c.get(FONT);
    c.deploy(2, chunkOf(2), '<meta name="sw-reset">');
    await c.open();
    expect([...c.caches.keys()]).toEqual([]);
    expect(c.unregister).toHaveBeenCalledTimes(1);
  });

  it('the reset tag works when the cached shell is broken', async () => {
    const c = core();
    const b1 = c.deploy(1);
    // A shell whose build cache is gone (evicted, or a bad worker's).
    c.caches.set('shell-v1', new Map([[SCOPE, html(b1)]]));
    c.caches.set('static-v1', new Map());
    c.deploy(2, chunkOf(2), '<meta name="sw-reset">');
    c.dropFile(entryOf(2)); // the reset build need not be whole
    await c.open();
    expect([...c.caches.keys()]).toEqual([]);
    expect(c.unregister).toHaveBeenCalledTimes(1);
  });

  it('a shell cached without its build is stored when it is served again (#407 final review)', async () => {
    const c = core();
    const b1 = c.deploy(1);
    // An earlier version left the shell; its files can't be fetched on activation.
    c.caches.set('shell-v1', new Map([[SCOPE, html(b1)]]));
    c.breakFile(chunkOf(1));
    const activate: FakeEvent = { respondWith: jest.fn(), waitUntil: jest.fn() };
    c.handlers.activate!(activate);
    await activate.waitUntil.mock.calls[0][0];
    expect(c.buildCaches()).toEqual([]); // the failed migration left nothing
    // The same shell from the network: not skipped as already cached.
    c.fixFile(chunkOf(1));
    await expect(c.open()).resolves.toBe(b1);
    expect([...c.caches.get(buildCache(b1))!.keys()].sort()).toEqual([chunkOf(1), entryOf(1), STATUS_BAR].sort());
    c.offline();
    await expect(c.open()).resolves.toBe(b1);
    await expect((await c.get(chunkOf(1))).text()).resolves.toBe('console.log("settings 1")');
  });

  it('a page load whose build download hangs frees the queue for the next build', async () => {
    const c = core();
    const b1 = c.deploy(1);
    await c.open();
    jest.useFakeTimers();
    const b2 = c.deploy(2);
    c.hang(chunkOf(2));
    const load = c.load();
    await load.respondWith.mock.calls[0][0];
    await until(() => c.net.mock.calls.some(([r]) => r.url === chunkOf(2)));
    jest.advanceTimersByTime(15_000);
    await load.waitUntil.mock.calls[0][0];
    await expect(c.cachedShell()).resolves.toBe(b1);
    expect(c.caches.has(buildCache(b2))).toBe(false);
    jest.useRealTimers();
    c.unhang(chunkOf(2));
    await c.open();
    await expect(c.cachedShell()).resolves.toBe(b2);
  });
});
