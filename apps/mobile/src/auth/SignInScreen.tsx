import { useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import { passkeysSupported } from '@/api/webauthn';

import { useAuth } from './AuthContext';

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401) return 'That passkey was not accepted. Try again.';
    if (err.status === 403) return 'Setup is closed or the setup token is wrong.';
    if (err.status === 409) return 'This account is already set up. Sign in instead.';
    return `The server returned an error (${err.status}).`;
  }
  if (err instanceof Error && err.name === 'NotAllowedError') {
    return 'The passkey prompt was cancelled or timed out.';
  }
  return err instanceof Error ? err.message : 'Something went wrong.';
}

/** Passkey sign-in, plus one-time owner setup with the bootstrap token. */
export function SignInScreen({ supported = passkeysSupported() }: { supported?: boolean }) {
  const { signIn, register } = useAuth();
  const [mode, setMode] = useState<'signIn' | 'setup'>('signIn');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [bootstrapToken, setBootstrapToken] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [deviceName, setDeviceName] = useState('Web browser');

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  if (!supported) {
    return (
      <View style={styles.container}>
        <Text accessibilityRole="header" style={styles.title}>Sign in</Text>
        <Text>This browser doesn&apos;t support passkeys. Use a current browser.</Text>
      </View>
    );
  }

  const canSetup = bootstrapToken.trim() && displayName.trim() && deviceName.trim();

  return (
    <View style={styles.container}>
      <Text accessibilityRole="header" style={styles.title}>
        {mode === 'signIn' ? 'Sign in' : 'First-time setup'}
      </Text>
      {mode === 'signIn' ? (
        <Pressable
          accessibilityRole="button"
          style={styles.button}
          disabled={busy}
          onPress={() => run(signIn)}
        >
          <Text style={styles.buttonText}>Sign in with a passkey</Text>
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
            style={styles.input}
          />
          <TextInput
            accessibilityLabel="Your name"
            placeholder="Your name"
            value={displayName}
            onChangeText={setDisplayName}
            maxLength={100}
            style={styles.input}
          />
          <TextInput
            accessibilityLabel="Device name"
            placeholder="Device name"
            value={deviceName}
            onChangeText={setDeviceName}
            maxLength={100}
            style={styles.input}
          />
          <Pressable
            accessibilityRole="button"
            style={[styles.button, !canSetup && styles.disabled]}
            disabled={busy || !canSetup}
            onPress={() =>
              run(async () => {
                await register({ bootstrapToken, displayName, deviceName });
                setBootstrapToken('');
              })
            }
          >
            <Text style={styles.buttonText}>Create passkey</Text>
          </Pressable>
        </View>
      )}
      {busy && <ActivityIndicator accessibilityLabel="Working" />}
      {error && (
        <Text accessibilityRole="alert" style={styles.error}>
          {error}
        </Text>
      )}
      <Pressable
        accessibilityRole="link"
        onPress={() => {
          setError(null);
          setMode(mode === 'signIn' ? 'setup' : 'signIn');
        }}
      >
        <Text style={styles.link}>
          {mode === 'signIn' ? 'First-time setup' : 'Back to sign in'}
        </Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 },
  title: { fontSize: 24, fontWeight: '600' },
  form: { width: '100%', maxWidth: 360, gap: 8 },
  input: { borderWidth: 1, borderColor: '#999', borderRadius: 8, padding: 10 },
  button: { backgroundColor: '#2f5cd6', borderRadius: 8, paddingVertical: 12, paddingHorizontal: 20 },
  buttonText: { color: '#fff', fontWeight: '600', textAlign: 'center' },
  disabled: { opacity: 0.5 },
  error: { color: '#b3261e' },
  link: { color: '#2f5cd6', textDecorationLine: 'underline' },
});
