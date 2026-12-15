/**
 * The theme: Direction B's colour tokens (`themeTokens.ts`), light or dark.
 *
 * Which one is used is the owner's Light / Dark / System choice (Phase 12,
 * D6), kept on this device only: web `localStorage`, native SecureStore. It
 * isn't secret and never leaves the device. "System" (the default) follows
 * the OS setting. Screens read it with `useTheme()`; outside a
 * `ThemeProvider` (tests, the hand-off page) it follows the OS.
 */
import * as SecureStore from 'expo-secure-store';
import { createContext, createElement, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Platform, useColorScheme } from 'react-native';

import { darkPalette, lightPalette } from '@/themeTokens';
import type { Palette } from '@/themeTokens';

export type Theme = Palette;

export const lightTheme: Theme = lightPalette;
export const darkTheme: Theme = darkPalette;

export type Appearance = 'system' | 'light' | 'dark';
export const APPEARANCES: readonly Appearance[] = ['system', 'light', 'dark'];

const KEY = 'app.appearance';

/** Where the choice is kept (a test seam). */
export interface AppearanceStore {
  load(): Promise<Appearance | null>;
  save(value: Appearance): Promise<void>;
  /** The saved choice, read at once where the store allows it (web), so the
   * first frame already has the right theme. */
  peek?(): Appearance | null;
}

function isAppearance(v: unknown): v is Appearance {
  return typeof v === 'string' && (APPEARANCES as readonly string[]).includes(v);
}

function webStorage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null; // storage blocked: the choice lasts for this visit only
  }
}

export const deviceAppearanceStore: AppearanceStore =
  Platform.OS === 'web'
    ? {
        peek() {
          const v = webStorage()?.getItem(KEY);
          return isAppearance(v) ? v : null;
        },
        async load() {
          return this.peek!();
        },
        async save(value) {
          webStorage()?.setItem(KEY, value);
        },
      }
    : {
        async load() {
          const v = await SecureStore.getItemAsync(KEY).catch(() => null);
          return isAppearance(v) ? v : null;
        },
        async save(value) {
          await SecureStore.setItemAsync(KEY, value).catch(() => undefined);
        },
      };

function peek(store: AppearanceStore): Appearance | null {
  try {
    return store.peek?.() ?? null;
  } catch {
    return null;
  }
}

/** Resolve the owner's choice against the OS scheme. */
export function themeFor(appearance: Appearance, os: string | null | undefined): Theme {
  const dark = appearance === 'system' ? os === 'dark' : appearance === 'dark';
  return dark ? darkTheme : lightTheme;
}

interface ThemeContextValue {
  appearance: Appearance;
  setAppearance: (value: Appearance) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

/** Holds the Light / Dark / System choice for everything inside it. */
export function ThemeProvider({
  children,
  store = deviceAppearanceStore,
}: {
  children: ReactNode;
  store?: AppearanceStore;
}) {
  // Web reads the saved choice before the first paint; no flash of the
  // other theme on load. Native reads it once SecureStore answers.
  // `chosen`: the owner picked one here, so a slow saved read that answers
  // later doesn't overwrite it.
  const [state, setState] = useState<{ appearance: Appearance; chosen: boolean }>(() => ({
    appearance: peek(store) ?? 'system',
    chosen: false,
  }));
  const { appearance } = state;
  useEffect(() => {
    let live = true;
    void store
      .load()
      .then((v) => {
        if (live && v) setState((s) => (s.chosen ? s : { appearance: v, chosen: false }));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [store]);
  const setAppearance = useCallback(
    (value: Appearance) => {
      setState({ appearance: value, chosen: true });
      void store.save(value).catch(() => undefined);
    },
    [store],
  );
  const value = useMemo(() => ({ appearance, setAppearance }), [appearance, setAppearance]);
  return createElement(ThemeContext.Provider, { value }, children);
}

/** The owner's choice and a setter. Outside a provider: System, and a no-op. */
export function useAppearance(): ThemeContextValue {
  return useContext(ThemeContext) ?? { appearance: 'system', setAppearance: () => undefined };
}

/** The theme for the owner's choice (or the OS setting under System). */
export function useTheme(): Theme {
  const os = useColorScheme();
  const ctx = useContext(ThemeContext);
  return themeFor(ctx?.appearance ?? 'system', os);
}

/** Width at which the tab bar moves to the side (tablet and desktop). */
export const WIDE_BREAKPOINT = 768;

/**
 * Background of the selected item in the wide-screen side rail: a light tint
 * of the primary colour over the rail's surface. It is solid, so its contrast
 * with the primary-coloured label can be checked (#557).
 */
export function railSelectedBackground(t: Theme, amount = 0.1): string {
  return mix(t.surface, t.primary, amount);
}

/** `a` with `amount` of `b` mixed in; both `#rrggbb`. */
export function mix(a: string, b: string, amount: number): string {
  const channel = (hex: string, i: number) => parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16);
  return (
    '#' +
    [0, 1, 2]
      .map((i) => Math.round(channel(a, i) * (1 - amount) + channel(b, i) * amount))
      .map((v) => v.toString(16).padStart(2, '0'))
      .join('')
  );
}
