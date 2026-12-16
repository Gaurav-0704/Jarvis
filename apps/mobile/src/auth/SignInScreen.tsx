import { useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import { EXISTING_PASSKEY_MESSAGE, isExistingPasskeyError, passkeysSupported } from '@/api/webauthn';
import { ThemedText as Text } from '@/components/ThemedText';
import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';

import { useAuth } from './AuthContext';
import { KeepSignedIn } from './KeepSignedIn';
import { linkCodeFromHash, LinkThisDevice } from './LinkThisDevice';

/** Used when the device name is left empty (#379). */
export const DEFAULT_DEVICE = 'Web browser';

type Mode = 'signIn' | 'setup' | 'recover' | 'link';

function message(err: unknown, mode: Mode): string {
  if (err instanceof ApiError) {
    if (err.status === 429) return 'Too many tries. Wait a few minutes, then try again.';
    if (err.status === 401 && mode === 'recover') {
      return 'That code was not accepted. Each code works once; check it or use another.';
    }
    if (err.status === 401) return 'That passkey was not accepted. Try again.';
    if (err.status === 403) return 'Setup is closed or the setup token is wrong.';
    if (err.status === 409) return 'This account is already set up. Sign in instead.';
    return `The server returned an error (${err.status}).`;
  }
  // Only forms that create a passkey (#529): sign-in can raise the same
  // error for a request that is still pending.
  if (mode !== 'signIn' && isExistingPasskeyError(err)) return EXISTING_PASSKEY_MESSAGE;
  if (err instanceof Error && err.name === 'NotAllowedError') {
    return 'The passkey prompt was cancelled or timed out.';
  }
  return err instanceof Error ? err.message : 'Something went wrong.';
}

/** Passkey sign-in, one-time owner setup with the bootstrap token, and
 * recovery with a one-time code when every passkey is lost (#16). */
export function SignInScreen({ supported = passkeysSupported() }: { supported?: boolean }) {
  const t = useTheme();
  const { signIn, register, recover } = useAuth();
  // The QR code from a signed-in device opens the app at #link=<code> (#45).
  const [linkCode] = useState(() =>
    linkCodeFromHash(typeof window === 'undefined' ? undefined : window.location?.hash),
  );
  const [mode, setMode] = useState<Mode>(linkCode ? 'link' : 'signIn');
  useEffect(() => {
    // Read once; don't leave the code in the address bar or history.
    if (linkCode && typeof window !== 'undefined' && window.history?.replaceState) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search);
    }
  }, [linkCode]);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [bootstrapToken, setBootstrapToken] = useState('');
  const [displayName, setDisplayName] = useState('');
  // Empty, with the suggestion as a placeholder: a pre-filled value made
  // typing append to it (#379).
  const [deviceName, setDeviceName] = useState('');
  const name = deviceName.trim() || DEFAULT_DEVICE;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(message(err, mode));
    } finally {
      setBusy(false);
    }
  }

  if (!supported) {
    return (
      <View style={[styles.container, { backgroundColor: t.background }]}>
        <Text accessibilityRole="header" style={[styles.title, { color: t.text }]}>Sign in</Text>
        <Text>This browser doesn&apos;t support passkeys. Use a current browser.</Text>
      </View>
    );
  }

  const canSetup = bootstrapToken.trim() && displayName.trim();
  const canRecover = code.trim();
  const title = {
    signIn: 'Sign in',
    setup: 'First-time setup',
    recover: 'Use a recovery code',
    link: 'Link this device',
  }[mode];

  function switchTo(next: Mode) {
    setError(null);
    setCode('');
    setMode(next);
  }

  return (
    <View style={[styles.container, { backgroundColor: t.background }]}>
      <Text accessibilityRole="header" style={[styles.title, { color: t.text }]}>
        {title}
      </Text>
      {mode === 'link' ? (
        <LinkThisDevice initialCode={linkCode ?? ''} />
      ) : mode === 'recover' ? (
        <View style={styles.form}>
          <Text>
            Lost every passkey? Enter one of your recovery codes, then create a new passkey on this
            device. The code is used up even if the passkey step fails, and every other session is
            signed out.
          </Text>
          <TextInput
            accessibilityLabel="Recovery code"
            placeholder="XXXX-XXXX-XXXX-XXXX-XXXX"
            autoCapitalize="characters"
            autoComplete="off"
            autoCorrect={false}
            value={code}
            maxLength={40}
            onChangeText={setCode}
            placeholderTextColor={t.muted}
            style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
          />
          <TextInput
            accessibilityLabel="Device name"
            placeholder={`Device name (${DEFAULT_DEVICE})`}
            value={deviceName}
            onChangeText={setDeviceName}
            maxLength={100}
            placeholderTextColor={t.muted}
            style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
          />
          <Pressable
            accessibilityRole="button"
            style={[styles.button, { backgroundColor: t.primary }, !canRecover && styles.disabled]}
            disabled={busy || !canRecover}
            onPress={() =>
              run(async () => {
                const entered = code;
                setCode('');
                await recover({ code: entered, deviceName: name });
              })
            }
          >
            <Text style={[styles.buttonText, { color: t.onPrimary }]}>Recover and create passkey</Text>
          </Pressable>
        </View>
      ) : mode === 'signIn' ? (
        <Pressable
          accessibilityRole="button"
          style={[styles.button, { backgroundColor: t.primary }]}
          disabled={busy}
          onPress={() => run(signIn)}
        >
          <Text style={[styles.buttonText, { color: t.onPrimary }]}>Sign in with a passkey</Text>
        </Pressable>
      ) : (
        <View style={styles.form}>
          <TextInput
            accessibilityLabel="Setup token"
            placeholder="Setup token"
            secureTextEntry
            autoCapitalize="none"
            autoComplete="off"
            value={bootstrapToken}
            onChangeText={setBootstrapToken}
            placeholderTextColor={t.muted}
            style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
          />
          <TextInput
            accessibilityLabel="Your name"
            placeholder="Your name"
            value={displayName}
            onChangeText={setDisplayName}
            maxLength={100}
            placeholderTextColor={t.muted}
            style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
          />
          <TextInput
            accessibilityLabel="Device name"
            placeholder={`Device name (${DEFAULT_DEVICE})`}
            value={deviceName}
            onChangeText={setDeviceName}
            maxLength={100}
            placeholderTextColor={t.muted}
            style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
          />
          <Pressable
            accessibilityRole="button"
            style={[styles.button, { backgroundColor: t.primary }, !canSetup && styles.disabled]}
            disabled={busy || !canSetup}
            onPress={() =>
              run(async () => {
                await register({ bootstrapToken, displayName, deviceName: name });
                setBootstrapToken('');
              })
            }
          >
            <Text style={[styles.buttonText, { color: t.onPrimary }]}>Create passkey</Text>
          </Pressable>
        </View>
      )}
      {mode !== 'recover' && <KeepSignedIn />}
      {busy && <ActivityIndicator accessibilityLabel="Working" />}
      {error && (
        <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
          {error}
        </Text>
      )}
      {mode === 'signIn' ? (
        <>
          <Pressable accessibilityRole="link" onPress={() => switchTo('link')}>
            <Text style={[styles.link, { color: t.primary }]}>I have a link code</Text>
          </Pressable>
          <Pressable accessibilityRole="link" onPress={() => switchTo('recover')}>
            <Text style={[styles.link, { color: t.primary }]}>Use a recovery code</Text>
          </Pressable>
          <Pressable accessibilityRole="link" onPress={() => switchTo('setup')}>
            <Text style={[styles.link, { color: t.primary }]}>First-time setup</Text>
          </Pressable>
        </>
      ) : (
        <Pressable accessibilityRole="link" onPress={() => switchTo('signIn')}>
          <Text style={[styles.link, { color: t.primary }]}>Back to sign in</Text>
        </Pressable>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: space.md, padding: space.lg },
  title: { ...type.title },
  form: { width: '100%', maxWidth: 360, gap: space.sm },
  input: { borderWidth: 1, borderRadius: radius.sm, padding: space.md, ...type.body },
  button: { borderRadius: radius.control, paddingVertical: space.md, paddingHorizontal: space.gutter },
  buttonText: { ...type.label, textAlign: 'center' },
  disabled: { opacity: 0.5 },
  error: {},
  link: { ...type.callout, textDecorationLine: 'underline' },
});
