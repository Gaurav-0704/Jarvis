/**
 * Where Google sends the browser after consent (#161). A static app page:
 * it reads `code` and `state` from the URL once per page load (a second
 * render or mount reuses them, #367), removes them from the address bar and
 * history after the first render, and posts them to the core with this
 * session and its proof. The core checks the state belongs to this owner and session.
 */
import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError, RequestTimeoutError } from '@/api/client';
import { onSignedOut, useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Screen } from '@/components/Screen';
import { appHref } from '@/navigation';
import { accessTag, isActive } from '@/google/access';
import { useTheme } from '@/theme';

/** The callback's parameters, from a URL search string. */
export function callbackParams(search: string): { code: string; state: string } | { error: string } {
  const params = new URLSearchParams(search);
  const error = params.get('error');
  if (error) return { error: error === 'access_denied' ? 'You declined access.' : 'Google returned an error.' };
  const code = params.get('code');
  const state = params.get('state');
  if (!code || !state) return { error: 'The link is incomplete. Start again from Settings.' };
  return { code, state };
}

/** How long to wait for the core to redeem the code before saying so. */
export const REDEEM_TIMEOUT_MS = 30_000;

function messageFor(err: unknown): string {
  if (err instanceof RequestTimeoutError) {
    return 'Connecting took too long. Check Settings, and start again from there if Gmail isn’t connected.';
  }
  if (err instanceof ApiError) {
    switch (err.detail) {
      case 'invalid_state':
        return 'This sign-in link expired or was started elsewhere. Start again from Settings.';
      case 'scope_refused':
        return 'Google granted more than read-only access, so it was refused and revoked.';
      case 'scope_refused_reconnect':
        return (
          'Google granted more than read-only access, so it was refused and revoked. ' +
          'That also ended the existing Gmail connection: connect again from Settings.'
        );
      case 'other_account_connected':
        return 'Another Gmail account is connected. Disconnect it first.';
      case 'code_refused':
        return 'Google didn’t accept the sign-in. Start again from Settings.';
      default:
        return `The server returned an error (${err.status}).`;
    }
  }
  return err instanceof Error ? err.message : 'Something went wrong.';
}

// The address bar's query, read once per page load: clearing it must not
// lose the code for a render or mount that comes after (#367).
let taken: string | null = null;
// The code is single-use: one redemption per code, shared by every mount
// (a remount awaits the same promise and shows its result; #387 review).
const redeemed = new Map<string, Promise<{ account: string }>>();
// Mounted callback screens. The query and redemption are forgotten only when
// the last one is gone AND the address is no longer the callback page: the
// sign-in gate can swap the screen out for a while, on the same address,
// while a redemption is in flight, and the remount must find it (#387 review).
let mounted = 0;
let leaving: ReturnType<typeof setTimeout> | undefined;

/** The callback parameters, read from the address bar the first time only. */
export function takeCallbackParams(): ReturnType<typeof callbackParams> {
  if (taken === null) {
    taken = typeof window === 'undefined' ? '' : (window.location?.search ?? '');
  }
  return callbackParams(taken);
}

/** Forget what was read and redeemed (the page was left, or a new load). */
export function forgetCallbackParams(): void {
  if (leaving !== undefined) clearTimeout(leaving);
  leaving = undefined;
  taken = null;
  redeemed.clear();
}

// A session that ends forgets it all: the next sign-in on this tab (maybe
// another owner) must never see this one's result (#387 review).
onSignedOut(forgetCallbackParams);

/** Redeem `code` once; every caller gets the same promise. */
export function redeemOnce(
  code: string,
  redeem: () => Promise<{ account: string }>,
): Promise<{ account: string }> {
  let pending = redeemed.get(code);
  if (pending === undefined) {
    pending = redeem();
    redeemed.set(code, pending);
  }
  return pending;
}

/** Whether the address bar still shows the callback page. */
function onCallbackPage(): boolean {
  return typeof window !== 'undefined' && (window.location?.pathname ?? '').endsWith('/google-callback');
}

/** Redeem with a deadline: a hung request ends in an error, not a spinner forever. */
export async function redeemWithin<T>(
  run: (signal: AbortSignal) => Promise<T>,
  ms: number = REDEEM_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  try {
    return await run(controller.signal);
  } finally {
    clearTimeout(timer);
  }
}

/** Keep the single-use code out of the address bar, history and screenshots. */
function clearAddressBar(): void {
  if (typeof window !== 'undefined' && window.history && window.location?.search) {
    window.history.replaceState(null, '', window.location.pathname);
  }
}

export default function GoogleCallbackScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [params] = useState(takeCallbackParams);
  const [result, setResult] = useState<{ text: string; failed: boolean } | null>(null);

  useEffect(() => {
    clearAddressBar(); // after the parameters were taken, never during render
    mounted += 1;
    if (leaving !== undefined) clearTimeout(leaving);
    leaving = undefined;
    return () => {
      mounted -= 1;
      if (mounted === 0) {
        // Wait a tick so a navigation away has updated the address.
        leaving = setTimeout(() => {
          leaving = undefined;
          if (mounted === 0 && !onCallbackPage()) forgetCallbackParams();
        }, 0);
      }
    };
  }, []);

  useEffect(() => {
    if ('error' in params) return;
    let live = true;
    redeemOnce(params.code, () =>
      redeemWithin((signal) => call((api) => api.googleCallback(params.code, params.state, signal))),
    )
      .then(async (done) => {
        // Name what Google granted, not what was asked for (#375); if the
        // status can't be read, say connected without claiming a scope.
        const granted = await call((api) => api.googleStatus()).catch(() => null);
        const text =
          granted && isActive(granted)
            ? `Connected ${done.account} (${accessTag(granted)}).`
            : `Connected ${done.account}.`;
        if (live) setResult({ text, failed: false });
      })
      .catch((err: unknown) => live && setResult({ text: messageFor(err), failed: true }));
    return () => {
      live = false;
    };
  }, [call, params]);

  const failed = 'error' in params || (result?.failed ?? false);
  const message = 'error' in params ? params.error : (result?.text ?? 'Connecting Gmail…');

  return (
    <Screen>
      <View style={styles.wrap}>
        <Text accessibilityRole={failed ? 'alert' : 'text'} style={{ color: failed ? t.danger : t.text }}>
          {message}
        </Text>
        <Button label="Back to Settings" onPress={() => router.replace(appHref('/settings/connections') as never)} />
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  wrap: { padding: 16, gap: 12 },
});
