/**
 * "Stop all outbound" (#70): while on, the executor refuses every action,
 * approved or not. Turning it off needs a passkey check (handled by `call`).
 */
import { useEffect, useState } from 'react';
import { StyleSheet, Switch, Text, View } from 'react-native';

import { useAuth } from '@/auth/AuthContext';
import { useTheme } from '@/theme';

export function OutboundSwitch() {
  const t = useTheme();
  const { call, refresh } = useAuth();
  const [stopped, setStopped] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    call((api) => api.outbound())
      .then((s) => active && setStopped(s.stopped))
      .catch(() => active && setError("Couldn't read the setting."));
    return () => {
      active = false;
    };
  }, [call]);

  async function change(on: boolean) {
    setError(null);
    try {
      setStopped((await call((api) => api.setOutbound(on))).stopped);
      // Stopping ended kept sessions on the server (ADR 0041): drop this
      // device's stored copy too.
      if (on) await refresh().catch(() => undefined);
    } catch (err) {
      setError(err instanceof Error && err.name === 'NotAllowedError' ? 'The passkey prompt was cancelled.' : "Couldn't change it.");
    }
  }

  return (
    <View style={styles.wrap}>
      <View style={styles.row}>
        <Text style={{ color: stopped ? t.danger : t.text, flex: 1 }}>
          {stopped === null ? '…' : stopped ? 'On: nothing leaves the system' : 'Off'}
        </Text>
        <Switch
          accessibilityLabel="Stop all outbound"
          value={stopped ?? true}
          disabled={stopped === null}
          onValueChange={(on) => void change(on)}
        />
      </View>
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
  row: { flexDirection: 'row', alignItems: 'center', gap: 8 },
});
