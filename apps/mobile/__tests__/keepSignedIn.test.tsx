/** "Keep me signed in on this device" (#397, ADR 0041). */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { useEffect } from 'react';
import { Text } from 'react-native';

import type { ApiClient, Me } from '@/api/client';
import { DPOP_ID_KEY } from '@/api/dpop';
import type { KeptRecord, KeptStorage } from '@/api/dpop';
import { AuthProvider, useAuth } from '@/auth/AuthContext';
import type { AuthContextValue } from '@/auth/AuthContext';
import { KeepSignedIn } from '@/auth/KeepSignedIn';
import { defaultKeep, makeWebTokenStore } from '@/auth/tokenStore';

const DAY = 24 * 3600 * 1000;
const T0 = Date.parse('2026-12-06T10:00:00Z');

/** sessionStorage for one tab: a cold start is a new one. */
function tab(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (k) => data.get(k) ?? null,
    key: (i) => [...data.keys()][i] ?? null,
    removeItem: (k) => void data.delete(k),
    setItem: (k, v) => void data.set(k, v),
  };
}

/** IndexedDB's kept record: survives the app being closed. */
function disk(): KeptStorage & { record: KeptRecord | null } {
  const d = {
    record: null as KeptRecord | null,
    get: async () => d.record,
    put: async (r: KeptRecord) => {
      d.record = r;
    },
    delete: async () => {
      d.record = null;
    },
  };
  return d;
}

const expires = new Date(T0 + 7 * DAY).toISOString();

describe('kept session storage', () => {
  it('survives a cold start, with the id of its key', async () => {
    const kept = disk();
    const first = tab();
    first.setItem(DPOP_ID_KEY, 'key-1'); // the prover made this key at sign-in
    await makeWebTokenStore(kept, () => first, () => T0).save('jvs_kept', { expiresAt: expires });

    const cold = tab(); // the app was closed: a new tab, nothing in it
    const store = makeWebTokenStore(kept, () => cold, () => T0 + DAY);
    expect(await store.load()).toBe('jvs_kept');
    expect(cold.getItem(DPOP_ID_KEY)).toBe('key-1'); // the prover finds its key
    expect(kept.record?.token).toBe('jvs_kept');
  });

  it('is gone at its absolute expiry (7 days)', async () => {
    const kept = disk();
    const first = tab();
    await makeWebTokenStore(kept, () => first, () => T0).save('jvs_kept', { expiresAt: expires });
    const justBefore = makeWebTokenStore(kept, tab, () => T0 + 7 * DAY - 1000);
    expect(await justBefore.load()).toBe('jvs_kept'); // control
    const after = makeWebTokenStore(kept, tab, () => T0 + 7 * DAY);
    expect(await after.load()).toBeNull();
    expect(kept.record).toBeNull();
  });

  it('keeps nothing when not kept, and forgets on sign-out or unkeep', async () => {
    const kept = disk();
    const here = tab();
    const store = makeWebTokenStore(kept, () => here, () => T0);
    await store.save('jvs_tab');
    expect(kept.record).toBeNull();
    expect(await makeWebTokenStore(kept, tab, () => T0).load()).toBeNull(); // cold start: signed out

    await store.save('jvs_kept', { expiresAt: expires });
    expect(kept.record).not.toBeNull();
    await store.unkeep?.();
    expect(kept.record).toBeNull();
    expect(await store.load()).toBe('jvs_kept'); // this tab still has it

    await store.save('jvs_kept', { expiresAt: expires });
    await store.clear();
    expect(kept.record).toBeNull();
    expect(await store.load()).toBeNull();
  });

  it('another tab signing in unkept or signing out leaves this tab’s kept session alone', async () => {
    const kept = disk();
    const a = tab();
    a.setItem(DPOP_ID_KEY, 'key-a');
    const tabA = makeWebTokenStore(kept, () => a, () => T0);
    await tabA.save('jvs_a', { expiresAt: expires });

    const b = tab();
    b.setItem(DPOP_ID_KEY, 'key-b');
    const tabB = makeWebTokenStore(kept, () => b, () => T0);
    await tabB.save('jvs_b'); // B signs in, not kept
    await tabB.unkeep?.(); // B's /me says not kept
    await tabB.clear(); // B signs out
    expect(kept.record).toEqual({ token: 'jvs_a', keyId: 'key-a', expiresAt: expires }); // A's record and key stay paired

    await tabA.clear(); // control: A's own sign-out does forget it
    expect(kept.record).toBeNull();
  });

  it('deletes the key of an expired session', async () => {
    const kept = disk();
    const first = tab();
    first.setItem(DPOP_ID_KEY, 'key-1');
    await makeWebTokenStore(kept, () => first, () => T0).save('jvs_kept', { expiresAt: expires });
    const dropKey = jest.fn(async () => undefined);
    const before = makeWebTokenStore(kept, tab, () => T0 + DAY, dropKey);
    expect(await before.load()).toBe('jvs_kept');
    expect(dropKey).not.toHaveBeenCalled(); // control: still valid
    const after = makeWebTokenStore(kept, tab, () => T0 + 7 * DAY, dropKey);
    expect(await after.load()).toBeNull();
    expect(dropKey).toHaveBeenCalledWith('key-1');
  });

  it('never replaces a key this tab already made (a link in progress)', async () => {
    const kept = disk();
    const first = tab();
    first.setItem(DPOP_ID_KEY, 'key-1');
    await makeWebTokenStore(kept, () => first, () => T0).save('jvs_kept', { expiresAt: expires });
    const linking = tab();
    linking.setItem(DPOP_ID_KEY, 'link-key'); // a device link made its own key
    expect(await makeWebTokenStore(kept, () => linking, () => T0 + DAY).load()).toBeNull();
    expect(linking.getItem(DPOP_ID_KEY)).toBe('link-key');
    expect(kept.record?.token).toBe('jvs_kept'); // the kept session is still there
    const same = tab();
    same.setItem(DPOP_ID_KEY, 'key-1'); // control: the same key restores
    expect(await makeWebTokenStore(kept, () => same, () => T0 + DAY).load()).toBe('jvs_kept');
  });

  it('never uses localStorage', () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { readFileSync } = require('fs') as typeof import('fs');
    for (const file of ['src/auth/tokenStore.ts', 'src/api/dpop.ts']) {
      const code = readFileSync(`${__dirname}/../${file}`, 'utf8').replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, '');
      expect(code).not.toMatch(/localStorage/);
    }
  });
});

describe('the default', () => {
  const media = (standalone: boolean) => ({
    matchMedia: (q: string) => ({ matches: standalone && q === '(display-mode: standalone)' }),
  });

  it('is on in the Home Screen app and off in a browser tab', () => {
    expect(defaultKeep('web', media(false), { standalone: true })).toBe(true); // iOS Home Screen
    expect(defaultKeep('web', media(true), {})).toBe(true); // installed web app
    expect(defaultKeep('web', media(false), {})).toBe(false); // a desktop tab
    expect(defaultKeep('ios', media(true), { standalone: true })).toBe(false); // native: not this
  });
});

const ME: Me = { user_id: 'u1', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd1' };

function fakeApi(me: Me) {
  const ceremony = { challenge_id: 'c1', options: { challenge: 'AQ' } };
  const api = {
    loginOptions: jest.fn(async () => ceremony),
    loginVerify: jest.fn(async (_c: string, _cred: unknown, keep: boolean) => ({
      token: 'jvs_new',
      expires_at: expires,
      user_id: 'u1',
      device_id: 'd1',
      kept: keep,
    })),
    me: jest.fn(async () => me),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    approveOptions: jest.fn(async () => ({ challenge_id: 'a9', options: { challenge: 'h' }, payload: {} })),
    approveVerify: jest.fn(async () => ({ id: 'a1', status: 'approved' })),
  };
  return api as unknown as ApiClient & typeof api;
}

const passkeys = { create: jest.fn(async () => ({ id: 'new' })), get: jest.fn(async () => ({ id: 'cred' })) };

const seen: { ctx: AuthContextValue | null } = { ctx: null };
function Probe() {
  const auth = useAuth();
  useEffect(() => {
    seen.ctx = auth;
  }, [auth]);
  return <Text testID="state">{auth.state.status}</Text>;
}
const ctx = () => {
  if (!seen.ctx) throw new Error('not mounted');
  return seen.ctx;
};

describe('signing in with keep', () => {
  beforeEach(() => passkeys.get.mockClear());

  it('asks the server to keep it, keeps it, and still asks for the passkey to approve', async () => {
    const kept = disk();
    const store = makeWebTokenStore(kept, tab, () => T0);
    const api = fakeApi({ ...ME, kept: true });
    await render(
      <AuthProvider store={store} passkeys={passkeys} makeClient={() => api}>
        <Probe />
        <KeepSignedIn />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    expect(screen.getByLabelText('Keep me signed in on this device')).toHaveProp('value', false);
    await act(async () => {
      fireEvent(screen.getByLabelText('Keep me signed in on this device'), 'valueChange', true);
    });
    await act(() => ctx().signIn());
    expect(api.loginVerify).toHaveBeenCalledWith('c1', { id: 'cred' }, true);
    expect(kept.record).toEqual({ token: 'jvs_new', keyId: null, expiresAt: expires });

    passkeys.get.mockClear();
    await act(async () => {
      await ctx().approve('a1');
    });
    expect(passkeys.get).toHaveBeenCalledWith({ challenge: 'h' }); // a kept session isn't consent
  });

  it('forgets the kept copy when the server no longer keeps the session', async () => {
    const kept = disk();
    kept.record = { token: 'jvs_kept', keyId: 'k', expiresAt: expires };
    const store = makeWebTokenStore(kept, tab, () => T0);
    const api = fakeApi({ ...ME, kept: false }); // e.g. after the kill switch
    await render(
      <AuthProvider store={store} passkeys={passkeys} makeClient={() => api}>
        <Probe />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedIn'));
    expect(api.setToken).toHaveBeenCalledWith('jvs_kept');
    expect(kept.record).toBeNull();
  });
});
