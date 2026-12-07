/**
 * Session token storage (ADR 0004; kept sessions, ADR 0041).
 *
 * Web: per-tab `sessionStorage` (cleared when the tab closes) with an
 * in-memory fallback. Never `localStorage`. When the owner chose "Keep me
 * signed in on this device", the token, the id of its non-extractable DPoP
 * key and the session's expiry are also kept in IndexedDB next to that key,
 * so a cold start of the Home Screen app finds them. The token is useless
 * without the key (every request needs a proof by it), and the server can
 * end the session at any time. Native: SecureStore (the OS keychain or
 * keystore, this device only). The token is never logged.
 */
import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';

import { browserKeptStorage, browserKeyStorage, DPOP_ID_KEY } from '@/api/dpop';
import type { KeptStorage } from '@/api/dpop';

export interface TokenStore {
  load(): Promise<string | null>;
  /** Save the session; with `kept`, keep it across app restarts until its expiry. */
  save(token: string, kept?: { expiresAt: string } | null): Promise<void>;
  clear(): Promise<void>;
  /** Forget the kept copy only (the server no longer keeps this session). */
  unkeep?(): Promise<void>;
}

const KEY = 'core.session';

function sessionStore(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage;
  } catch {
    return null; // storage blocked (privacy mode): memory only
  }
}

/** A web store over the given kept storage (test seam). `dropKey` deletes
 * a DPoP key pair that only an expired kept session used. */
export function makeWebTokenStore(
  kept: KeptStorage | null,
  tab: () => Storage | null = sessionStore,
  now: () => number = () => Date.now(),
  dropKey: (id: string) => Promise<void> = async () => undefined,
): TokenStore {
  let memory: string | null = null;
  const current = () => tab()?.getItem(KEY) ?? memory;
  /** One kept record per device, shared by every tab. A tab forgets it only
   * when it is this tab's own session (same token): another tab signing in
   * unkept or signing out must not end a session kept elsewhere, nor orphan
   * that session's key. */
  const forget = async (mine: string | null = current()) => {
    if (!kept) return;
    const record = await kept.get().catch(() => null);
    if (!record || record.token !== mine) return;
    await kept.delete().catch(() => undefined);
  };
  return {
    async load() {
      const here = tab()?.getItem(KEY) ?? memory;
      if (here) return here;
      const record = kept ? await kept.get().catch(() => null) : null;
      if (!record) return null;
      if (!(Date.parse(record.expiresAt) > now())) {
        await kept?.delete().catch(() => undefined); // past its absolute expiry: sign in again
        if (record.keyId) await dropKey(record.keyId).catch(() => undefined);
        return null;
      }
      const pending = tab()?.getItem(DPOP_ID_KEY) ?? null;
      // This tab already made its own key (a sign-in or a device link in
      // progress): leave it alone rather than swap in the kept session's.
      if (pending && pending !== record.keyId) return null;
      // A cold start: put the kept session back where this tab looks.
      memory = record.token;
      tab()?.setItem(KEY, record.token);
      if (record.keyId) tab()?.setItem(DPOP_ID_KEY, record.keyId);
      return record.token;
    },
    async save(token, keep) {
      const previous = current();
      memory = token;
      tab()?.setItem(KEY, token);
      if (keep && kept) {
        const keyId = tab()?.getItem(DPOP_ID_KEY) ?? null;
        await kept
          .put({ token, keyId, expiresAt: keep.expiresAt })
          .catch(() => undefined); // no IndexedDB: this tab only, as before
      } else {
        await forget(previous); // this tab's earlier kept session, if any
      }
    },
    async clear() {
      const mine = current();
      memory = null;
      tab()?.removeItem(KEY);
      await forget(mine);
    },
    unkeep: () => forget(),
  };
}

export const webTokenStore: TokenStore =
  typeof indexedDB === 'undefined'
    ? makeWebTokenStore(null)
    : makeWebTokenStore(browserKeptStorage(), sessionStore, () => Date.now(), (id) =>
        browserKeyStorage().delete(id),
      );

export const nativeTokenStore: TokenStore = {
  load: () => SecureStore.getItemAsync(KEY),
  save: (token) =>
    SecureStore.setItemAsync(KEY, token, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    }),
  clear: () => SecureStore.deleteItemAsync(KEY),
};

/** The store for the current platform. */
export const tokenStore: TokenStore = Platform.OS === 'web' ? webTokenStore : nativeTokenStore;

/**
 * The default for "Keep me signed in on this device" (ADR 0041): on in the
 * Home Screen app (a phone the owner carries, behind its lock), off in a
 * browser tab (more often shared; closing the tab ends the session).
 */
export function defaultKeep(
  os: string = Platform.OS,
  win: { matchMedia?: (q: string) => { matches: boolean } } | undefined = typeof window ===
  'undefined'
    ? undefined
    : window,
  nav: { standalone?: boolean } | undefined = typeof navigator === 'undefined'
    ? undefined
    : (navigator as { standalone?: boolean }),
): boolean {
  if (os !== 'web' || !win) return false;
  if (nav?.standalone === true) return true; // iOS Home Screen app
  try {
    return win.matchMedia?.('(display-mode: standalone)').matches ?? false;
  } catch {
    return false;
  }
}
