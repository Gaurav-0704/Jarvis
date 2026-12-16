/**
 * The page a native app opens in the system browser sheet to use the owner's
 * passkeys (#263, ADR 0023). It runs on the server's own origin, without a
 * session: the URL fragment carries what it needs and never reaches a server.
 *
 * - Step-up and approve: `#t=<one-time token>&s=<state>`. The page shows what
 *   is being done, runs the passkey prompt and sends the result to the app.
 * - Link: `#k=link&j=<app key thumbprint>&v=<verifier hash>&s=<state>`. The
 *   owner types the link code from a signed-in device; the pending link is
 *   bound to the app's key. The page never sees the link id or the number.
 *
 * The result goes back as `<app scheme>://handoff?code=<result code>&state=<state>`;
 * the app claims it with its verifier and its own key.
 */
import Constants from 'expo-constants';
import { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, StyleSheet, TextInput, View } from 'react-native';

import { ApiClient, ApiError } from '@/api/client';
import type { HandoffView } from '@/api/client';
import type { Json } from '@/api/webauthn';
import {
  createPasskey,
  EXISTING_PASSKEY_MESSAGE,
  getPasskey,
  isExistingPasskeyError,
} from '@/api/webauthn';
import { Button } from '@/components/Button';
import { ThemedText as Text } from '@/components/ThemedText';
import { NAME_CHARACTERS_MESSAGE, NameRefusedError, sendingName } from '@/settings';
import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';

import { linkCodeFromInput } from './LinkThisDevice';

/** The native app's URL scheme, from its own config (app.json `scheme`).
 * Never written here: the product name stays out of the code. */
export function appScheme(): string | null {
  const s = Constants.expoConfig?.scheme;
  const v = Array.isArray(s) ? s[0] : s;
  return typeof v === 'string' && /^[a-z][a-z0-9+.-]{0,31}$/.test(v) ? v : null;
}
const B64_256 = /^[A-Za-z0-9_-]{43}$/;
const STATE = /^[A-Za-z0-9_-]{16,64}$/;
const TOKEN = /^[A-Za-z0-9_-]{16,128}$/;

export type HandoffParams =
  | { kind: 'session'; token: string; state: string }
  | { kind: 'link'; jkt: string; verifierHash: string; state: string };

/** The hand-off named by a URL fragment, or null if it isn't a valid one. */
export function handoffFromHash(hash: string | undefined): HandoffParams | null {
  if (!hash) return null;
  const p = new URLSearchParams(hash.replace(/^#/, ''));
  const state = p.get('s') ?? '';
  if (!STATE.test(state)) return null;
  if (p.get('k') === 'link') {
    const jkt = p.get('j') ?? '';
    const verifierHash = p.get('v') ?? '';
    if (!B64_256.test(jkt) || !B64_256.test(verifierHash)) return null;
    return { kind: 'link', jkt, verifierHash, state };
  }
  const token = p.get('t') ?? '';
  return TOKEN.test(token) ? { kind: 'session', token, state } : null;
}

/** Where the result goes: back to the app, with the state it chose. */
export function returnUrl(code: string, state: string, scheme = appScheme()): string {
  if (!scheme) throw new Error('no app scheme');
  return `${scheme}://handoff?code=${encodeURIComponent(code)}&state=${encodeURIComponent(state)}`;
}

export { isHandoffPath } from './handoffPath';

const STARTED_IN_APP = 'Only continue if you started this in the app on your phone.';

/** ``linking``: the link form, which creates a passkey (so an
 * InvalidStateError is one already on this device, #529; sign-in can raise
 * it for a pending request). Its options call marks a refused name (#528). */
function errorText(err: unknown, linking = false): string {
  if (err instanceof ApiError) {
    if (err.status === 410) return 'This request has ended. Start again in the app.';
    if (err.status === 401) return 'That passkey or code was not accepted. Start again in the app.';
    if (err.status === 409) return 'This approval is no longer waiting. Start again in the app.';
    if (err.status === 400 && err.detail === 'payload_changed') {
      return 'The proposal changed after you opened it. Nothing was approved. Start again in the app.';
    }
    if (err.status === 429) return 'Too many tries. Wait a few minutes, then start again in the app.';
    return `The server returned an error (${err.status}).`;
  }
  if (err instanceof NameRefusedError) return NAME_CHARACTERS_MESSAGE;
  if (linking && isExistingPasskeyError(err)) return EXISTING_PASSKEY_MESSAGE;
  if (err instanceof Error && err.name === 'NotAllowedError') {
    return 'The passkey prompt was cancelled. Start again in the app.';
  }
  return 'Something went wrong. Start again in the app.';
}

export interface HandoffDeps {
  api?: ApiClient;
  passkeys?: { create: (o: Json) => Promise<Json>; get: (o: Json) => Promise<Json> };
  /** Sends the result to the app (default: navigate to the app-scheme URL). */
  finish?: (url: string) => void;
  hash?: string;
  /** The app's URL scheme (default: from the app config). */
  scheme?: string;
}

export function HandoffPage({ api, passkeys, finish, hash, scheme }: HandoffDeps) {
  const t = useTheme();
  const client = useMemo(() => api ?? new ApiClient({}), [api]);
  const keys = passkeys ?? { create: createPasskey, get: getPasskey };
  const done = finish ?? ((url: string) => window.location.assign(url));
  const [params] = useState(() =>
    handoffFromHash(hash ?? (typeof window === 'undefined' ? undefined : window.location?.hash)),
  );
  const [view, setView] = useState<HandoffView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [finished, setFinished] = useState(false);
  const [code, setCode] = useState('');
  const [name, setName] = useState('iPhone');

  useEffect(() => {
    // Read once; don't leave the token in the address bar or history.
    if (hash === undefined && typeof window !== 'undefined' && window.history?.replaceState) {
      // After the router's own first URL update, which would put it back.
      const timer = setTimeout(
        () => window.history.replaceState(null, '', window.location.pathname),
        0,
      );
      return () => clearTimeout(timer);
    }
    return undefined;
  }, [hash]);

  useEffect(() => {
    if (params?.kind !== 'session') return;
    client
      .handoffView(params.token)
      .then(setView)
      .catch((err: unknown) => setError(errorText(err)));
  }, [client, params]);

  async function run(action: () => Promise<string>, linking = false) {
    if (!params) return;
    setBusy(true);
    setError(null);
    try {
      const result = await action();
      setFinished(true);
      done(returnUrl(result, params.state, scheme ?? appScheme()));
    } catch (err) {
      setError(errorText(err, linking));
    } finally {
      setBusy(false);
    }
  }

  if (!params) {
    return (
      <View style={[styles.box, { backgroundColor: t.background }]}>
        <Text accessibilityRole="alert">This page is opened by the app. Start again in the app.</Text>
      </View>
    );
  }
  if (finished) {
    return (
      <View style={[styles.box, { backgroundColor: t.background }]}>
        <Text accessibilityRole="alert">Done. Going back to the app.</Text>
      </View>
    );
  }

  if (params.kind === 'link') {
    const linkCode = linkCodeFromInput(code);
    return (
      <View style={[styles.box, { backgroundColor: t.background }]}>
        <Text accessibilityRole="header" style={[styles.title, { color: t.text }]}>
          Link this phone
        </Text>
        <Text>
          On a device that is already signed in, open Settings, Devices, Link a new device. Enter the
          code it shows, then create a passkey. {STARTED_IN_APP}
        </Text>
        <TextInput
          accessibilityLabel="Link code"
          placeholder="XXXX-XXXX-XXXX"
          placeholderTextColor={t.muted}
          autoCapitalize="characters"
          autoCorrect={false}
          value={code}
          maxLength={300}
          onChangeText={setCode}
          style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
        />
        <TextInput
          accessibilityLabel="Name for this device"
          value={name}
          maxLength={64}
          onChangeText={setName}
          placeholderTextColor={t.muted}
          style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
        />
        <Button
          label="Continue with a passkey"
          disabled={busy || !linkCode || !name.trim()}
          onPress={() =>
            void run(async () => {
              // Only this call sends the name: its 422 is the name (#528).
              const ceremony = await sendingName(client.linkOptions(linkCode, name.trim()));
              const credential = await keys.create(ceremony.options);
              const { result_code } = await client.handoffLinkVerify(
                ceremony.challenge_id,
                credential,
                params.jkt,
                params.verifierHash,
              );
              return result_code;
            }, true)
          }
        />
        {busy && <ActivityIndicator accessibilityLabel="Working" />}
        {error && (
          <Text accessibilityRole="alert" style={{ color: t.danger }}>
            {error}
          </Text>
        )}
      </View>
    );
  }

  const title = view?.kind === 'approve' ? 'Approve' : 'Confirm it’s you';
  return (
    <View style={[styles.box, { backgroundColor: t.background }]}>
      <Text accessibilityRole="header" style={[styles.title, { color: t.text }]}>
        {title}
      </Text>
      {!view && !error && <ActivityIndicator accessibilityLabel="Loading" />}
      {view?.kind === 'approve' && (
        <View style={[styles.card, { borderColor: t.border }]}>
          <Text style={styles.strong}>{view.summary}</Text>
          {view.action && <Text style={{ color: t.muted }}>{`Action: ${view.action}`}</Text>}
          {view.risk && <Text style={{ color: t.muted }}>{`${view.risk} risk`}</Text>}
          {view.payload &&
            Object.entries(view.payload).map(([k, v]) => (
              <Text key={k} selectable>{`${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`}</Text>
            ))}
        </View>
      )}
      {view?.kind === 'step_up' && <Text>The app asked you to confirm with your passkey.</Text>}
      {view && <Text>{STARTED_IN_APP}</Text>}
      {view && (
        <Button
          label={view.kind === 'approve' ? 'Approve with a passkey' : 'Continue with a passkey'}
          disabled={busy}
          onPress={() =>
            void run(async () => {
              const ceremony = await client.handoffOptions(params.token);
              // Sign only what was shown: the signed payload must be the one
              // on screen (#263 review).
              if (
                view.kind === 'approve' &&
                JSON.stringify(ceremony.payload ?? null) !== JSON.stringify(view.payload ?? null)
              ) {
                throw new ApiError(400, 'payload_changed');
              }
              const credential = await keys.get(ceremony.options);
              const { result_code } = await client.handoffVerify(
                params.token,
                ceremony.challenge_id,
                credential,
              );
              return result_code;
            })
          }
        />
      )}
      {busy && <ActivityIndicator accessibilityLabel="Working" />}
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: {
    flex: 1,
    justifyContent: 'center',
    gap: space.md,
    padding: space.lg,
    maxWidth: 560,
    alignSelf: 'center',
    width: '100%',
  },
  title: { ...type.title },
  card: { gap: space.xs, padding: space.md, borderWidth: 1, borderRadius: radius.sm },
  strong: { fontWeight: '600' },
  input: { borderWidth: 1, borderRadius: radius.sm, padding: space.md, ...type.body },
});
