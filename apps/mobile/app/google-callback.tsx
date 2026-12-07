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

import { ApiError } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Screen } from '@/components/Screen';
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

function messageFor(err: unknown): string {
  if (err instanceof ApiError) {
    switch (err.detail) {
      case 'invalid_state':
        return 'This sign-in link expired or was started elsewhere. Start again from Settings.';
      case 'scope_refused':
        return 'Google granted more than read-only access, so it was refused and revoked.';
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
// Mounted callback screens; when the last one goes and none comes back on
// the next tick, the page was left: forget the query and the redemption so
// coming back in-app can't send an old code.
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
  taken = null;
  redeemed.clear();
}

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
        // A remount (React StrictMode, the sign-in gate) comes back at once.
        leaving = setTimeout(() => {
          leaving = undefined;
          if (mounted === 0) forgetCallbackParams();
        }, 0);
      }
    };
  }, []);

  useEffect(() => {
    if ('error' in params) return;
    let live = true;
    redeemOnce(params.code, () => call((api) => api.googleCallback(params.code, params.state)))
      .then((done) => live && setResult({ text: `Connected ${done.account} (read-only).`, failed: false }))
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
        <Button label="Back to Settings" onPress={() => router.replace('/settings')} />
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  wrap: { padding: 16, gap: 12 },
});
