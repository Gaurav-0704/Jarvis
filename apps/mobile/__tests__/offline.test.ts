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
  respondWith: jest.Mock;
  waitUntil: jest.Mock;
}
interface FakeRequest {
  url: string;
  method: string;
  mode: string;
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
    keys: async () => [...caches.keys()],
    delete: async (n: string) => caches.delete(n),
  };
  const self = {
    addEventListener: (type: string, fn: Handler) => (handlers[type] = fn),
    registration: { scope: 'https://laptop.test/app/' },
    location: { origin: 'https://laptop.test' },
    skipWaiting: () => undefined,
    clients: { claim: async () => undefined },
  };
  const code = readFileSync(join(__dirname, '..', 'public', 'sw.js'), 'utf8');
  // Timers from the test's global, so jest's fake timers drive the worker's.
  const timers = { setTimeout: (fn: () => void, ms: number) => setTimeout(fn, ms), clearTimeout: (t: ReturnType<typeof setTimeout>) => clearTimeout(t) };
  class Response {
    constructor(readonly body: string) {}
  }
  vm.runInNewContext(code, { self, caches: cacheApi, fetch: network, URL, Response, ...timers });
  return { handlers, caches };
}

function fire(handlers: Record<string, Handler>, url: string, method = 'GET', mode = 'cors') {
  const event: FakeEvent = { request: { url, method, mode }, respondWith: jest.fn(), waitUntil: jest.fn() };
  handlers.fetch!(event);
  return event;
}

function html(body = '<html>build-1</html>'): unknown {
  return {
    ok: true,
    type: 'basic',
    headers: { get: () => 'text/html; charset=utf-8' },
    text: async () => body,
    clone() {
      return this;
    },
  };
}

describe('service worker offline shell', () => {
  it('never handles API calls, writes or other origins', () => {
    const net = jest.fn();
    const { handlers } = loadWorker(net);
    for (const [url, method, mode] of [
      ['https://laptop.test/auth/me', 'GET', 'cors'],
      ['https://laptop.test/tasks', 'GET', 'navigate'],
      ['https://laptop.test/app/', 'POST', 'navigate'],
      ['https://evil.test/app/', 'GET', 'navigate'],
      ['https://laptop.test/app/', 'GET', 'cors'], // the version check (#76)
    ] as const) {
      expect(fire(handlers, url, method, mode).respondWith).not.toHaveBeenCalled();
    }
    expect(net).not.toHaveBeenCalled();
  });

  it('serves the network shell, and the cached shell when the laptop is away', async () => {
    let up = true;
    const page = html();
    const { handlers, caches } = loadWorker(async () => {
      if (!up) throw new TypeError('offline');
      return page;
    });
    const first = fire(handlers, 'https://laptop.test/app/task/123', 'GET', 'navigate');
    await expect(first.respondWith.mock.calls[0][0]).resolves.toBe(page);
    expect([...caches.get('shell-v1')!.keys()]).toEqual(['https://laptop.test/app/']);
    up = false;
    const second = fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate');
    await expect(second.respondWith.mock.calls[0][0]).resolves.toBe(page);
  });

  it('does not cache a non-HTML or failed shell response', async () => {
    const json = {
      ok: true,
      type: 'basic',
      headers: { get: () => 'application/json' },
      text: async () => '{}',
      clone() {
        return this;
      },
    };
    const { handlers, caches } = loadWorker(async () => json);
    const event = fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate');
    await event.respondWith.mock.calls[0][0];
    expect(caches.get('shell-v1')?.size ?? 0).toBe(0);
  });

  it('a new build clears the old static files as a set', async () => {
    let page = html('<html>build-1</html>');
    const file = { ok: true, type: 'basic', clone() { return this; } };
    const { handlers, caches } = loadWorker(async (r) => (r.mode === 'navigate' ? page : file));
    const asset = 'https://laptop.test/app/_expo/static/js/web/entry-aaa111.js';
    await fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate').respondWith.mock.calls[0][0];
    await fire(handlers, asset).respondWith.mock.calls[0][0];
    // Same build again: its files stay.
    await fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate').respondWith.mock.calls[0][0];
    expect(caches.get('static-v1')?.size).toBe(1);
    // A new build: the old set goes, the new shell is cached.
    page = html('<html>build-2</html>');
    await fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate').respondWith.mock.calls[0][0];
    expect(caches.has('static-v1')).toBe(false);
    expect(caches.get('shell-v1')?.get('https://laptop.test/app/')).toBe(page);
  });

  it('a new build drops the cached icon font with the other static files (#381)', async () => {
    let page = html('<html>build-1</html>');
    const file = { ok: true, type: 'basic', clone() { return this; } };
    const net = jest.fn(async (r: { mode?: string }) => (r.mode === 'navigate' ? page : file));
    const { handlers, caches } = loadWorker(net);
    const font =
      'https://laptop.test/app/assets/node_modules/@expo/vector-icons/Fonts/Ionicons.b4eb097d35f44ed943676fd56f6bdc51.ttf';
    await fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate').respondWith.mock.calls[0][0];
    await fire(handlers, font).respondWith.mock.calls[0][0];
    expect(caches.get('static-v1')?.has(font)).toBe(true);
    page = html('<html>build-2</html>');
    await fire(handlers, 'https://laptop.test/app/', 'GET', 'navigate').respondWith.mock.calls[0][0];
    expect(caches.has('static-v1')).toBe(false);
    // The next load fetches the font again rather than serving the old one.
    const before = net.mock.calls.length;
    await fire(handlers, font).respondWith.mock.calls[0][0];
    expect(net.mock.calls.length).toBe(before + 1);
  });

  describe('a slow network on load (#384)', () => {
    const SHELL = 'https://laptop.test/app/';
    const asset = 'https://laptop.test/app/_expo/static/js/web/entry-aaa111.js';
    const asset2 = 'https://laptop.test/app/_expo/static/js/web/entry-bbb222.js';
    const file = { ok: true, type: 'basic', clone() { return this; } };
    afterEach(() => jest.useRealTimers());

    /** A worker whose navigations wait for `release()`; files answer at once. */
    function slowWorker(first: unknown) {
      let page = first;
      let hold = false;
      let release: () => void = () => undefined;
      let fail = false;
      const net = jest.fn(async (r: FakeRequest) => {
        if (fail) throw new TypeError('offline');
        if (r.mode !== 'navigate') return file;
        if (hold) await new Promise<void>((resolve) => (release = resolve));
        return page;
      });
      const worker = loadWorker(net);
      const load = () => fire(worker.handlers, SHELL, 'GET', 'navigate');
      return {
        ...worker,
        net,
        load,
        setPage: (p: unknown) => {
          page = p;
        },
        slow: () => (hold = true),
        fast: () => (hold = false),
        offline: () => (fail = true),
        release: () => release(),
      };
    }

    async function settle() {
      for (let i = 0; i < 20; i++) await Promise.resolve();
    }

    /** A load the network answers after the wait: the cached shell is served. */
    async function slowLoad(w: ReturnType<typeof slowWorker>) {
      w.slow();
      const served = w.load().respondWith.mock.calls[0][0];
      await settle();
      jest.advanceTimersByTime(3000);
      const page = await served;
      w.release();
      await settle();
      w.fast();
      return page;
    }

    function cachedShell(w: ReturnType<typeof slowWorker>): Promise<string> {
      return (w.caches.get('shell-v1')!.get(SHELL) as { text(): Promise<string> }).text();
    }

    it('serves the cached shell after the wait; a late new build is not cached', async () => {
      const w = slowWorker(html('<html>build-1</html>'));
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      const old = w.caches.get('shell-v1')!.get(SHELL);
      jest.useFakeTimers();
      w.slow();
      w.setPage(html('<html>build-2</html>'));
      const served = w.load().respondWith.mock.calls[0][0];
      await settle();
      jest.advanceTimersByTime(2999);
      await settle();
      let done = false;
      void served.then(() => (done = true));
      await settle();
      expect(done).toBe(false); // still waiting for the network
      jest.advanceTimersByTime(1);
      await expect(served).resolves.toBe(old);
      // The network answers late with a new build: nothing in the cache
      // changes, so the cached shell still matches the cached files.
      w.release();
      await settle();
      await expect(cachedShell(w)).resolves.toBe('<html>build-1</html>');
      expect(w.caches.get('static-v1')?.has(asset)).toBe(true);
      // The next load the network answers in time takes the new build and
      // clears the old build's files.
      jest.useRealTimers();
      w.fast();
      await w.load().respondWith.mock.calls[0][0];
      await expect(cachedShell(w)).resolves.toBe('<html>build-2</html>');
      expect(w.caches.has('static-v1')).toBe(false);
    });

    it('offline after a slow load across a deploy: the cached build still opens (#407 review)', async () => {
      const w = slowWorker(html('<html>build-1</html>'));
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      jest.useFakeTimers();
      w.setPage(html('<html>build-2</html>')); // a deploy
      await slowLoad(w);
      w.offline();
      // The shell served offline and the entry bundle it loads are one build.
      const page = (await w.load().respondWith.mock.calls[0][0]) as { text(): Promise<string> };
      await expect(page.text()).resolves.toBe('<html>build-1</html>');
      const entry = fire(w.handlers, asset).respondWith.mock.calls[0][0];
      await expect(entry).resolves.toBe(file);
    });

    it('the static cache holds one build however many slow loads and deploys come', async () => {
      const w = slowWorker(html('<html>build-1</html>'));
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      jest.useFakeTimers();
      for (const build of ['build-2', 'build-3', 'build-4']) {
        w.setPage(html(`<html>${build}</html>`));
        await slowLoad(w);
        // The page on screen is build 1 and loads build 1's files.
        await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      }
      expect([...w.caches.get('static-v1')!.keys()]).toEqual([asset]);
      // On time again: build 4 takes over with only its own files.
      jest.useRealTimers();
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset2).respondWith.mock.calls[0][0];
      expect([...w.caches.get('static-v1')!.keys()]).toEqual([asset2]);
      await expect(cachedShell(w)).resolves.toBe('<html>build-4</html>');
    });

    it('a late answer with the same build changes nothing', async () => {
      const w = slowWorker(html('<html>build-1</html>'));
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      jest.useFakeTimers();
      await slowLoad(w);
      await expect(cachedShell(w)).resolves.toBe('<html>build-1</html>');
      expect(w.caches.get('static-v1')?.has(asset)).toBe(true);
    });

    it('a network that answers in time wins, and a new build clears the old files', async () => {
      const w = slowWorker(html('<html>build-1</html>'));
      await w.load().respondWith.mock.calls[0][0];
      await fire(w.handlers, asset).respondWith.mock.calls[0][0];
      jest.useFakeTimers();
      w.slow();
      const fresh = html('<html>build-2</html>');
      w.setPage(fresh);
      const event = w.load();
      const served = event.respondWith.mock.calls[0][0];
      await settle();
      jest.advanceTimersByTime(2000);
      w.release();
      await expect(served).resolves.toBe(fresh);
      expect(w.caches.has('static-v1')).toBe(false);
      await expect(cachedShell(w)).resolves.toBe('<html>build-2</html>');
    });

    it('offline: the cached shell at once, without waiting', async () => {
      const page = html();
      const w = slowWorker(page);
      await w.load().respondWith.mock.calls[0][0];
      jest.useFakeTimers();
      w.offline();
      await expect(w.load().respondWith.mock.calls[0][0]).resolves.toBe(page);
    });

    it('with nothing cached it waits for the network', async () => {
      jest.useFakeTimers();
      const page = html();
      const w = slowWorker(page);
      w.slow();
      const served = w.load().respondWith.mock.calls[0][0];
      await settle();
      jest.advanceTimersByTime(10_000);
      let done = false;
      void served.then(() => (done = true));
      await settle();
      expect(done).toBe(false);
      w.release();
      await expect(served).resolves.toBe(page);
    });
  });

  it('caches hashed static files, cache first', async () => {
    const file = { ok: true, type: 'basic', clone() { return this; } };
    const net = jest.fn(async () => file);
    const { handlers } = loadWorker(net);
    const url = 'https://laptop.test/app/_expo/static/js/web/entry-abc123.js';
    await fire(handlers, url).respondWith.mock.calls[0][0];
    await expect(fire(handlers, url).respondWith.mock.calls[0][0]).resolves.toBe(file);
    expect(net).toHaveBeenCalledTimes(1);
  });
  it('keeps content-hashed assets such as the icon font, so icons show offline (#381)', async () => {
    let up = true;
    const file = { ok: true, type: 'basic', clone() { return this; } };
    const net = jest.fn(async () => {
      if (!up) throw new TypeError('offline');
      return file;
    });
    const { handlers } = loadWorker(net);
    const font =
      'https://laptop.test/app/assets/node_modules/@expo/vector-icons/Fonts/Ionicons.b4eb097d35f44ed943676fd56f6bdc51.ttf';
    await fire(handlers, font).respondWith.mock.calls[0][0];
    up = false;
    await expect(fire(handlers, font).respondWith.mock.calls[0][0]).resolves.toBe(file);
    expect(net).toHaveBeenCalledTimes(1);
    // An asset without a content hash is left to the browser.
    expect(fire(handlers, 'https://laptop.test/app/assets/plain.ttf').respondWith).not.toHaveBeenCalled();
  });
  it('keeps the status-bar script the shell loads, so it opens when the laptop is away (#282)', async () => {
    let up = true;
    const file = { ok: true, type: 'basic', clone() { return this; } };
    const { handlers } = loadWorker(async () => {
      if (!up) throw new TypeError('offline');
      return file;
    });
    const url = 'https://laptop.test/app/status-bar.js';
    await fire(handlers, url).respondWith.mock.calls[0][0];
    up = false;
    await expect(fire(handlers, url).respondWith.mock.calls[0][0]).resolves.toBe(file);
    // Other public files are not the worker's business.
    expect(fire(handlers, 'https://laptop.test/app/icon.png').respondWith).not.toHaveBeenCalled();
  });
});
