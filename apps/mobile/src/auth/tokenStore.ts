/**
 * Session token storage (ADR 0004).
 *
 * Web: per-tab `sessionStorage` (cleared when the tab closes) with an
 * in-memory fallback. Never `localStorage`. Native: SecureStore (the OS
 * keychain or keystore, this device only). The token is never logged.
 */
import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';

export interface TokenStore {
  load(): Promise<string | null>;
  save(token: string): Promise<void>;
  clear(): Promise<void>;
}

const KEY = 'core.session';

function webStorage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage;
  } catch {
    return null; // storage blocked (privacy mode): memory only
  }
}

let memory: string | null = null;

export const webTokenStore: TokenStore = {
  async load() {
    return webStorage()?.getItem(KEY) ?? memory;
  },
  async save(token) {
    memory = token;
    webStorage()?.setItem(KEY, token);
  },
  async clear() {
    memory = null;
    webStorage()?.removeItem(KEY);
  },
};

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
