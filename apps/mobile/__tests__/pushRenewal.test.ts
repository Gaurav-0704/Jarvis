/**
 * Web Push renewal (Phase 9 re-plan, daily use on the iPhone Home Screen
 * app): the worker re-subscribes when the browser drops a subscription, the
 * app re-sends a subscription the server doesn't hold, a subscription made
 * with an old server key is replaced, and nothing is turned back on where the
 * owner turned notifications off.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';
import { webcrypto } from 'node:crypto';

import type { ApiClient, PushConfig } from '@/api/client';
import { statusLine, testMessage } from '@/push/PushSettings';
import { renewOnce } from '@/push/usePushRenewal';
import { endpointHash, OFF, renewal, sameKey, setWanted, wanted, WANTED_KEY } from '@/push/webPush';
import type { Env } from '@/push/webPush';
import { toBase64Url } from '@/api/base64url';

const KEY_BYTES = new Uint8Array(65).map((_, i) => (i * 7 + 4) % 256);
const KEY = toBase64Url(KEY_BYTES);
const OTHER_KEY = toBase64Url(new Uint8Array(65).fill(9));
const ENDPOINT = 'https://fcm.googleapis.com/fcm/send/abc';

beforeAll(() => {
  if (typeof globalThis.localStorage === 'undefined') {
    const data = new Map<string, string>();
    const store = {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, String(v)),
      removeItem: (k: string) => void data.delete(k),
      clear: () => data.clear(),
    };
    Object.defineProperty(globalThis, 'localStorage', { value: store, configurable: true });
  }
  if (!globalThis.crypto?.subtle) {
    Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true });
  }
});

// --- the worker -------------------------------------------------------------

function loadWorker() {
  const handlers: Record<string, (e: unknown) => void> = {};
  const subscribe = jest.fn(async () => ({}));
  const fetch = jest.fn();
  const self = {
    addEventListener: (type: string, fn: (e: unknown) => void) => (handlers[type] = fn),
    registration: { scope: 'https://laptop.test/app/', pushManager: { subscribe } },
    location: { origin: 'https://laptop.test' },
    skipWaiting: () => undefined,
    clients: { claim: async () => undefined },
  };
  const code = readFileSync(join(__dirname, '..', 'public', 'sw.js'), 'utf8');
  vm.runInNewContext(code, { self, caches: {}, fetch, URL });
  return { handlers, subscribe, fetch };
}

async function change(handlers: Record<string, (e: unknown) => void>, event: object) {
  let done: Promise<unknown> = Promise.resolve();
  handlers.pushsubscriptionchange!({ ...event, waitUntil: (p: Promise<unknown>) => (done = p) });
  await done;
}

describe('service worker pushsubscriptionchange', () => {
  it('re-subscribes with the same server key when the browser dropped it', async () => {
    const { handlers, subscribe, fetch } = loadWorker();
    await change(handlers, { oldSubscription: { options: { applicationServerKey: KEY_BYTES.buffer } } });
    expect(subscribe).toHaveBeenCalledWith({ userVisibleOnly: true, applicationServerKey: KEY_BYTES.buffer });
    expect(fetch).not.toHaveBeenCalled(); // no session in the worker: the app sends it
  });

  it('does nothing when the browser already made a new one, or without a key (control)', async () => {
    const { handlers, subscribe } = loadWorker();
    await change(handlers, { newSubscription: {}, oldSubscription: { options: { applicationServerKey: KEY_BYTES } } });
    await change(handlers, { oldSubscription: null });
    expect(subscribe).not.toHaveBeenCalled();
  });

  it('survives a refused re-subscribe', async () => {
    const { handlers, subscribe } = loadWorker();
    subscribe.mockRejectedValueOnce(new Error('denied'));
    await expect(
      change(handlers, { oldSubscription: { options: { applicationServerKey: KEY_BYTES } } }),
    ).resolves.toBeUndefined();
  });
});

// --- renewal in the app -----------------------------------------------------

function fakeSub(endpoint: string, key: Uint8Array | null) {
  return {
    options: { applicationServerKey: key ? key.buffer : null },
    unsubscribe: jest.fn(async () => true),
    toJSON: () => ({ endpoint, keys: { p256dh: 'p', auth: 'a' } }),
  };
}

function browser(existing: ReturnType<typeof fakeSub> | null, permission = 'granted') {
  const made = fakeSub('https://fcm.googleapis.com/fcm/send/new', KEY_BYTES);
  const pushManager = {
    getSubscription: jest.fn(async () => existing),
    subscribe: jest.fn(async () => made),
  };
  Object.defineProperty(globalThis, 'Notification', { value: { permission }, configurable: true });
  Object.defineProperty(globalThis.navigator, 'serviceWorker', {
    value: { getRegistration: jest.fn(async () => ({ pushManager })) },
    configurable: true,
  });
  return pushManager;
}

describe('renewal', () => {
  const A = 'owner-a';
  beforeEach(() => localStorage.clear());

  it('does nothing where the owner turned notifications off', async () => {
    const pm = browser(null);
    setWanted(null);
    expect(await renewal(KEY, null, A)).toBeNull();
    expect(pm.subscribe).not.toHaveBeenCalled();
    // Control: the same browser, turned on by this owner, re-subscribes without a prompt.
    setWanted(A);
    expect((await renewal(KEY, null, A))?.endpoint).toBe('https://fcm.googleapis.com/fcm/send/new');
    expect(pm.subscribe).toHaveBeenCalledTimes(1);
  });

  it("doesn't renew for someone else signed in on the same browser", async () => {
    const pm = browser(fakeSub(ENDPOINT, KEY_BYTES));
    setWanted(A);
    expect(await renewal(KEY, null, 'owner-b')).toBeNull();
    expect(pm.subscribe).not.toHaveBeenCalled();
  });

  it('never asks for permission', async () => {
    const pm = browser(null, 'default');
    setWanted(A);
    expect(await renewal(KEY, null, A)).toBeNull();
    expect(pm.subscribe).not.toHaveBeenCalled();
  });

  it('sends nothing when the server holds this endpoint, and re-sends a changed one', async () => {
    browser(fakeSub(ENDPOINT, KEY_BYTES));
    setWanted(A);
    expect(await renewal(KEY, await endpointHash(ENDPOINT), A)).toBeNull();
    expect((await renewal(KEY, 'a-different-hash', A))?.endpoint).toBe(ENDPOINT);
  });

  it('starts fresh when the server holds none, instead of re-sending a dead endpoint', async () => {
    // The push service answered 410 and the server dropped the row, but the
    // browser still returns the same subscription.
    const dead = fakeSub(ENDPOINT, KEY_BYTES);
    const pm = browser(dead);
    setWanted(A);
    const sub = await renewal(KEY, null, A);
    expect(dead.unsubscribe).toHaveBeenCalled();
    expect(pm.subscribe).toHaveBeenCalled();
    expect(sub?.endpoint).toBe('https://fcm.googleapis.com/fcm/send/new');
  });

  it('replaces a subscription made with an old server key', async () => {
    const old = fakeSub(ENDPOINT, new Uint8Array(65).fill(9));
    const pm = browser(old);
    setWanted(A);
    const sub = await renewal(KEY, await endpointHash(ENDPOINT), A);
    expect(old.unsubscribe).toHaveBeenCalled();
    expect(pm.subscribe).toHaveBeenCalled();
    expect(sub?.endpoint).toBe('https://fcm.googleapis.com/fcm/send/new');
  });

  it('compares keys byte for byte', () => {
    expect(sameKey(fakeSub(ENDPOINT, KEY_BYTES) as unknown as PushSubscription, KEY)).toBe(true);
    expect(sameKey(fakeSub(ENDPOINT, KEY_BYTES) as unknown as PushSubscription, OTHER_KEY)).toBe(false);
  });

  it('hashes like the server (SHA-256, hex)', async () => {
    expect(await endpointHash('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  });
});

describe('renewOnce', () => {
  const ENV: Env = {
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari',
    standalone: true,
    hasServiceWorker: true,
    hasPushManager: true,
    hasNotification: true,
  };
  const SUB = { endpoint: ENDPOINT, keys: { p256dh: 'p', auth: 'a' } };
  const A = 'owner-a';

  function api(config: PushConfig) {
    const put = jest.fn(async () => undefined);
    const client = { pushConfig: jest.fn(async () => config), putPushSubscription: put } as unknown as ApiClient;
    const call = <T,>(fn: (a: ApiClient) => Promise<T>) => fn(client);
    return { call, put };
  }

  beforeEach(() => localStorage.clear());

  it('sends a renewed subscription to the server', async () => {
    const { call, put } = api({ public_key: KEY, subscribed: true, endpoint_sha256: 'old' });
    const r = jest.fn(async () => SUB);
    expect(await renewOnce(call, ENV, A, { renewal: r })).toBe(true);
    expect(put).toHaveBeenCalledWith(SUB);
    expect(r).toHaveBeenCalledWith(KEY, 'old', A);
    expect(wanted(A)).toBe(true); // never set: the server's record counts as "turned on"
  });

  it('keeps "turned off here" off, even if the server still holds a subscription', async () => {
    // Turn-off reached the browser but the server's DELETE failed.
    setWanted(null);
    const { call, put } = api({ public_key: KEY, subscribed: true, endpoint_sha256: 'x' });
    browser(fakeSub(ENDPOINT, KEY_BYTES));
    expect(await renewOnce(call, ENV, A)).toBe(false);
    expect(put).not.toHaveBeenCalled();
    expect(localStorage.getItem(WANTED_KEY)).toBe(OFF);
  });

  it('sends nothing when renewal finds nothing to do (control)', async () => {
    const { call, put } = api({ public_key: KEY, subscribed: true });
    expect(await renewOnce(call, ENV, A, { renewal: jest.fn(async () => null) })).toBe(false);
    expect(put).not.toHaveBeenCalled();
  });

  it('skips Safari outside the Home Screen app and servers without push', async () => {
    const r = jest.fn(async () => SUB);
    const safari = { ...ENV, standalone: false };
    expect(await renewOnce(api({ public_key: KEY, subscribed: true }).call, safari, A, { renewal: r })).toBe(false);
    expect(await renewOnce(api({ public_key: null, subscribed: false }).call, ENV, A, { renewal: r })).toBe(false);
    expect(r).not.toHaveBeenCalled();
  });

  it('keeps the flag unset when the server holds nothing', async () => {
    const { call } = api({ public_key: KEY, subscribed: false });
    await renewOnce(call, ENV, A, { renewal: jest.fn(async () => null) });
    expect(localStorage.getItem(WANTED_KEY)).toBeNull();
  });
});

// --- what Settings says -----------------------------------------------------

describe('Settings > Notifications messages', () => {
  it('says what happened for this device', () => {
    expect(testMessage({ sent: 1, failed: 0, removed: 0, this_device: 'sent' })).toMatch(/accepted it for this device/);
    expect(testMessage({ sent: 0, failed: 0, removed: 1, this_device: 'removed' })).toMatch(/Turn notifications on again/);
    expect(testMessage({ sent: 0, failed: 1, removed: 0, this_device: 'failed' })).toMatch(/didn't accept it/);
    expect(testMessage({ sent: 1, failed: 0, removed: 0, this_device: 'none' })).toMatch(/not to this one/);
  });

  it('shows the last delivery or a failure', () => {
    const now = new Date('2026-12-06T15:00:00');
    expect(statusLine({ public_key: 'K', subscribed: false }, now)).toBeNull();
    expect(statusLine({ public_key: 'K', subscribed: true, failing: true }, now)).toMatch(/didn't go through/);
    expect(statusLine({ public_key: 'K', subscribed: true }, now)).toMatch(/Nothing delivered/);
    expect(
      statusLine({ public_key: 'K', subscribed: true, last_delivered_at: '2026-12-06T14:30:00' }, now),
    ).toMatch(/^Last delivered to this device: today, /);
  });
});
