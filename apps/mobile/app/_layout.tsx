import { router, Stack, usePathname } from 'expo-router';
import type { Href } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect, useRef, useState } from 'react';
import type { ComponentRef, ReactNode } from 'react';
import { ActivityIndicator, Platform, StyleSheet, View } from 'react-native';

import { AuthProvider, useAuth } from '@/auth/AuthContext';
import type { AuthState } from '@/auth/AuthContext';
import { HandoffPage, isHandoffPath } from '@/auth/HandoffPage';
import { SignInScreen } from '@/auth/SignInScreen';
import { CLOCK_MESSAGE } from '@/api/client';
import { Button } from '@/components/Button';
import { ThemedText as Text } from '@/components/ThemedText';
import { appBasePath, FALLBACK_ASSISTANT_NAME } from '@/config';
import { useEmailCheckOnOpen } from '@/google/emailCheck';
import { OfflineBanner, offlineMessage } from '@/offline/OfflineBanner';
import { registerShell } from '@/offline/registerShell';
import { lastContact } from '@/offline/status';
import { usePushRenewal } from '@/push/usePushRenewal';
import { ThemeProvider, useTheme } from '@/theme';
import { useInertWhile } from '@/useInertWhile';
import { primeReducedMotion } from '@/useReducedMotion';
import { watchForNewVersion } from '@/refresh/appVersion';

// The OS reduce-motion setting is read once at start, so screens mount
// knowing it (#648 review). The web reads its media query synchronously.
if (Platform.OS !== 'web') void primeReducedMotion();

/** A link code (#45) in the address bar, if a signed-in browser opened a
 * link QR code: the sign-in screen never reads it, so drop it here. */
function useDropLinkCodeWhenSignedIn(signedIn: boolean) {
  useEffect(() => {
    if (!signedIn || typeof window === 'undefined' || !window.location?.hash.startsWith('#link=')) return;
    window.history?.replaceState?.(null, '', window.location.pathname + window.location.search);
  }, [signedIn]);
}

/** Web: the route the app was opened at, relative to the app's base path. */
function openedRoute(): string | null {
  if (Platform.OS !== 'web' || typeof window === 'undefined') return null;
  const { pathname, search } = window.location;
  const base = appBasePath();
  const path = base && pathname.startsWith(base) ? pathname.slice(base.length) : pathname;
  return (path || '/') + search;
}

/** Routes that act as soon as they open: the Google callback redeems a
 * single-use code. They never mount before the core has accepted the
 * session, and the app never returns to them after a failed check: a second
 * mount would send the used code again and show an error although Gmail is
 * connected (#404 review). */
const ACTS_ON_OPEN = new Set(['/google-callback']);

export function actsOnOpen(pathname: string | null): boolean {
  return pathname !== null && ACTS_ON_OPEN.has(pathname.split('?')[0]!.replace(/\/+$/, '') || '/');
}

/** The screens mount while a saved session is checked (#384). If the check
 * ends in sign-in, offline or a clock error they unmount, and the router
 * moves the address to the app root. Once signed in again, go back to the
 * route the app was opened at, so a deep link (a push notification's task)
 * survives signing in or the laptop waking up. */
function useReturnAfterFailedCheck(state: AuthState) {
  const opened = useRef(openedRoute());
  const checking = useRef(false);
  const failed = useRef(false);
  useEffect(() => {
    if (state.status === 'loading') {
      if (state.resuming) checking.current = true;
      return;
    }
    if (state.status !== 'signedIn') {
      if (checking.current) failed.current = true;
      checking.current = false;
      return;
    }
    checking.current = false;
    const route = opened.current;
    if (!failed.current || !route || actsOnOpen(route)) return;
    failed.current = false;
    if (route !== openedRoute()) router.replace(route as Href);
  }, [state]);
}

/** Exported for tests (shell.test): the root layout wraps it in AuthProvider. */
export function Gate() {
  const { state, refresh, call } = useAuth();
  // The route the app opened at: a route that acts on open waits for the
  // session check instead of loading behind it.
  const pathname = usePathname();
  const [preload] = useState(() => !actsOnOpen(pathname));
  const screens = useRef<ComponentRef<typeof View>>(null);
  const checking = state.status === 'loading';
  useInertWhile(screens, checking);
  useDropLinkCodeWhenSignedIn(state.status === 'signedIn');
  useReturnAfterFailedCheck(state);
  // Web: keep this device's notifications working (renewal).
  usePushRenewal(call, state.status === 'signedIn' ? state.me.user_id : null);
  // Check email now when the app opens or comes back (#349).
  // Checks email on open; the tab header says when it last finished (#628).
  useEmailCheckOnOpen(call, state.status === 'signedIn' ? state.me.user_id : null);
  if (state.status === 'loading' && !(state.resuming && preload)) return <Spinner />;
  if (state.status === 'signedOut') return <SignInScreen />;
  if (state.status === 'clockWrong') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 }}>
        <Text accessibilityRole="alert">{CLOCK_MESSAGE}</Text>
        <Button label="Retry" onPress={() => void refresh().catch(() => undefined)} />
      </View>
    );
  }
  if (state.status === 'unreachable') {
    // The core runs on the owner's laptop, which may be asleep (#145).
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 }}>
        <Text accessibilityRole="alert">{offlineMessage(FALLBACK_ASSISTANT_NAME, lastContact())}</Text>
        <Button label="Retry" onPress={() => void refresh().catch(() => undefined)} />
      </View>
    );
  }
  // Signed in, or a saved session being checked. While it's checked the
  // screens are mounted but hidden: their code and first data load in
  // parallel with `/auth/me` rather than after it (#384). Nothing shows until
  // the core has accepted the session; a 401 from any call signs out. The
  // Stack keeps its place in the tree, so it isn't remounted when shown.
  // Hidden screens are also inert on web, so Tab can't reach their inputs.
  return (
    <View style={{ flex: 1 }}>
      {state.status === 'signedIn' && <OfflineBanner assistantName={state.me.assistant_name} />}
      <View
        ref={screens}
        // Laid out but invisible: `display: none` would give the navigator
        // no size, and it renders no screen until it has one.
        style={checking ? [StyleSheet.absoluteFill, { opacity: 0, pointerEvents: 'none' }] : { flex: 1 }}
        aria-hidden={checking}
        testID="app-screens"
      >
        <Stack screenOptions={{ headerShown: false }} />
      </View>
      {checking && <Spinner />}
    </View>
  );
}

function Spinner() {
  return (
    <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
      <ActivityIndicator accessibilityLabel="Loading" />
    </View>
  );
}

/** Root layout: everything is behind sign-in; tabs live in app/(tabs). */
export default function RootLayout() {
  // Web: reload when a new deploy is live and the app comes back (#76).
  useEffect(() => watchForNewVersion(), []);
  // Web: cache the app shell so it opens while the laptop is away (#145).
  useEffect(() => void registerShell(), []);
  // The page a native app opens in the browser sheet (#263): no session, no
  // sign-in screen; only the one-time hand-off from the URL fragment.
  if (isHandoffPath()) return <HandoffPage />;
  return (
    <ThemeProvider>
      <AuthProvider>
        <ThemedRoot>
          <Gate />
        </ThemedRoot>
      </AuthProvider>
    </ThemeProvider>
  );
}

/** The page behind every screen, and the status bar, in the chosen theme
 * (Light / Dark / System, Phase 12 D6). Web: the document follows too, so
 * form controls and the area around the app match. */
function ThemedRoot({ children }: { children: ReactNode }) {
  const t = useTheme();
  useEffect(() => {
    if (Platform.OS !== 'web' || typeof document === 'undefined') return;
    document.documentElement.style.colorScheme = t.dark ? 'dark' : 'light';
    document.body.style.backgroundColor = t.background;
  }, [t]);
  return (
    <View style={{ flex: 1, backgroundColor: t.background }}>
      {children}
      <StatusBar style={t.dark ? 'light' : 'dark'} />
    </View>
  );
}
