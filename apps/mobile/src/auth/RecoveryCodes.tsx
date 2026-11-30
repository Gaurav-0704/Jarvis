/**
 * Settings card for one-time recovery codes (#16).
 *
 * Shows how many unused codes are left. Creating a new set needs a passkey
 * check (step-up, handled by `call`) and replaces the old set. The new codes
 * are held in component state only while shown: never stored, logged or
 * sent anywhere else, and dropped when the owner confirms they saved them.
 */
import { useCallback, useEffect, useState } from 'react';
import { Platform, StyleSheet, Text, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { RecoveryStatus } from '@/api/client';
import { Button } from '@/components/Button';
import { Card } from '@/components/Card';
import { useTheme } from '@/theme';

import { useAuth } from './AuthContext';

function messageFor(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return 'That needs a fresh passkey check. Try again.';
    return `The server returned an error (${err.status}).`;
  }
  if (err instanceof Error && err.name === 'NotAllowedError') return 'The passkey prompt was cancelled.';
  return err instanceof Error ? err.message : 'Something went wrong.';
}

export function RecoveryCodes() {
  const t = useTheme();
  const { call } = useAuth();
  const [status, setStatus] = useState<RecoveryStatus | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchStatus = useCallback(() => call((api) => api.recoveryStatus()), [call]);
  const load = useCallback(async () => setStatus(await fetchStatus()), [fetchStatus]);

  useEffect(() => {
    let active = true;
    fetchStatus()
      .then((s) => active && setStatus(s))
      .catch((err: unknown) => active && setError(messageFor(err)));
    return () => {
      active = false;
    };
  }, [fetchStatus]);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const result = await call((api) => api.newRecoveryCodes());
      setCodes(result.codes);
      await load();
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  const remaining = status?.remaining ?? 0;
  return (
    <View style={styles.wrap}>
      {status && (
        <Text style={{ color: remaining > 2 ? t.text : t.danger }}>
          {remaining === 0
            ? 'You have no recovery codes. Create a set now, while you can still sign in.'
            : `${remaining} unused recovery code${remaining === 1 ? '' : 's'} left.`}
        </Text>
      )}
      {codes ? (
        <Card>
          <Text accessibilityRole="alert" style={{ color: t.text, fontWeight: '600' }}>
            Save these codes somewhere safe now. They won&apos;t be shown again. Each works once.
          </Text>
          <View accessibilityLabel="New recovery codes" style={styles.codes}>
            {codes.map((c) => (
              <Text key={c} selectable style={[styles.code, { color: t.text }]}>
                {c}
              </Text>
            ))}
          </View>
          <Button label="I've saved them" onPress={() => setCodes(null)} />
        </Card>
      ) : (
        <Button
          label={remaining === 0 ? 'Create recovery codes' : 'Replace recovery codes'}
          disabled={busy || status === null}
          onPress={() => void create()}
        />
      )}
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { gap: 8 },
  codes: { gap: 4, paddingVertical: 8 },
  code: {
    fontFamily: Platform.select({ web: 'ui-monospace, monospace', default: 'monospace' }),
    fontSize: 16,
    letterSpacing: 1,
  },
});
