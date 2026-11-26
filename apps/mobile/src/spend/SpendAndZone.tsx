import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';

import type { Spend, UserSettings } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

/** "$1.23 of $5.00" from the API's decimal strings. */
export function money(spent: string, limit: string): string {
  const fmt = (v: string) => `$${Number(v).toFixed(2)}`;
  return `${fmt(spent)} of ${fmt(limit)}`;
}

/** Model spend against the caps (#49), in the owner's time zone. */
export function SpendSummary() {
  const t = useTheme();
  const { call } = useAuth();
  const [spend, setSpend] = useState<Spend | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      call((api) => api.spend())
        .then((s) => {
          setSpend(s);
          setError(null);
        })
        .catch((err: unknown) => setError(errorText(err))),
    [call],
  );
  useEffect(() => {
    void load();
  }, [load]);
  // Spend changes as calls run; reload when Settings is opened again (#76).
  useRefreshOnFocus(load);

  if (error) {
    return (
      <Text accessibilityRole="alert" style={{ color: t.danger }}>
        {error}
      </Text>
    );
  }
  if (!spend) return <Text style={{ color: t.muted }}>Loading spend…</Text>;
  return (
    <View style={styles.box}>
      <Text style={{ color: t.text }}>Today: {money(spend.day.spent_usd, spend.day.limit_usd)}</Text>
      <Text style={{ color: t.text }}>
        This month: {money(spend.month.spent_usd, spend.month.limit_usd)}
      </Text>
    </View>
  );
}

/** IANA names: letters, then up to two /segments. The server checks the zone exists. */
export const ZONE_PATTERN = /^[A-Za-z]+(?:\/[A-Za-z0-9_+-]+){0,2}$/;

/** Time zone (#55): briefs, nudges and budget days follow it. */
export function TimeZoneSetting({
  settings,
  onSaved,
}: {
  settings: UserSettings;
  onSaved: (s: UserSettings) => void;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [zone, setZone] = useState(settings.time_zone ?? '');
  const [status, setStatus] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  const clean = zone.trim();
  const valid = ZONE_PATTERN.test(clean);
  const changed = clean !== settings.time_zone;

  async function save() {
    setBusy(true);
    try {
      onSaved(await call((api) => api.updateTimeZone(clean)));
      setStatus({ text: 'Time zone saved.', error: false });
    } catch (err) {
      setStatus({
        text: errorText(err).startsWith("Couldn't load (422)")
          ? 'That isn’t a known time zone, e.g. America/New_York.'
          : errorText(err).replace("Couldn't load", "Couldn't save"),
        error: true,
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <View style={styles.box}>
      <TextInput
        accessibilityLabel="Time zone"
        value={zone}
        maxLength={64}
        autoCapitalize="none"
        onChangeText={setZone}
        style={[styles.input, { color: t.text, borderColor: valid || !clean ? t.border : t.danger }]}
      />
      <Button label="Save time zone" disabled={busy || !valid || !changed} onPress={() => void save()} />
      {status && (
        <Text accessibilityRole={status.error ? 'alert' : 'text'} style={{ color: status.error ? t.danger : t.muted }}>
          {status.text}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6 },
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
});
