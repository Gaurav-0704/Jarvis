/**
 * "Emails read per day" (#351): how many emails the inbox reader may read
 * each day, 0 to 200; 0 pauses reading (mail waits, nothing is lost). The
 * server's own ceiling applies above it. Raising it needs a passkey check
 * (handled by `call`); each change is recorded by the server.
 */
import { useEffect, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';

import type { EmailReading as Reading } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

export const MAX_EMAILS_PER_DAY = 200;
/** Rough model cost of reading one email, in US dollars (today's rate). */
export const COST_PER_EMAIL_USD = 0.004;

/** The typed number, if it's a whole number in bounds. */
export function parseLimit(text: string): number | null {
  const clean = text.trim();
  if (!/^\d{1,3}$/.test(clean)) return null;
  const n = Number(clean);
  return n <= MAX_EMAILS_PER_DAY ? n : null;
}

/** "about $0.16 a day at most", or the pause note for 0. */
export function costText(perDay: number): string {
  if (perDay === 0) return 'Reading is paused: new mail is kept and read once you raise this.';
  return `Costs roughly $${(perDay * COST_PER_EMAIL_USD).toFixed(2)} a day at most (about $${COST_PER_EMAIL_USD} per email; approximate).`;
}

/** The line about the server's ceiling, when it's below the owner's value. */
export function ceilingText(r: Reading): string | null {
  if (r.server_cap >= r.daily_limit) return null;
  return `This server allows at most ${r.server_cap} a day, so ${r.effective} are read.`;
}

export function EmailReading({ assistantName }: { assistantName: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [reading, setReading] = useState<Reading | null>(null);
  const [text, setText] = useState('');
  const [status, setStatus] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    call((api) => api.emailReading())
      .then((r) => {
        if (!active) return;
        setReading(r);
        setText(String(r.daily_limit));
      })
      .catch((err: unknown) => active && setStatus({ text: errorText(err), error: true }));
    return () => {
      active = false;
    };
  }, [call]);

  const value = parseLimit(text);
  const changed = reading !== null && value !== null && value !== reading.daily_limit;

  async function save() {
    if (value === null) return;
    setBusy(true);
    setStatus(null);
    try {
      const r = await call((api) => api.setEmailReading(value));
      setReading(r);
      setText(String(r.daily_limit));
      setStatus({ text: r.daily_limit === 0 ? 'Email reading paused.' : 'Saved.', error: false });
    } catch (err) {
      setStatus({
        text:
          err instanceof Error && err.name === 'NotAllowedError'
            ? 'The passkey prompt was cancelled.'
            : errorText(err).replace("Couldn't load", "Couldn't save"),
        error: true,
      });
    } finally {
      setBusy(false);
    }
  }

  const ceiling = reading ? ceilingText(reading) : null;
  return (
    <View style={styles.box}>
      <Text style={{ color: t.text }}>{`Emails ${assistantName} reads per day`}</Text>
      <TextInput
        accessibilityLabel={`Emails ${assistantName} reads per day`}
        value={text}
        maxLength={3}
        keyboardType="number-pad"
        inputMode="numeric"
        onChangeText={setText}
        editable={reading !== null}
        style={[styles.input, { color: t.text, borderColor: value !== null || !text ? t.border : t.danger }]}
      />
      {reading && (
        // The cost of what is actually read: never above the server's ceiling.
        <Text style={{ color: t.muted }}>{costText(Math.min(value ?? reading.daily_limit, reading.server_cap))}</Text>
      )}
      {ceiling && <Text style={{ color: t.muted }}>{ceiling}</Text>}
      {value === null && text.trim() !== '' && (
        <Text style={{ color: t.danger }}>{`A whole number from 0 to ${MAX_EMAILS_PER_DAY}.`}</Text>
      )}
      <Button label="Save limit" disabled={busy || !changed} onPress={() => void save()} />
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
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8, maxWidth: 120 },
});
