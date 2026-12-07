/**
 * "Ask me first above" (ADR 0043 D4, #419): when a planned reply could cost
 * more than this in model calls, the assistant stops before running it and
 * waits for "Go ahead". 0 asks every time. Raising it needs a passkey check
 * (handled by `call`); each change is recorded by the server.
 */
import { useEffect, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';

import type { Spending } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

export const MAX_ASK_FIRST_USD = 100;

/** The typed amount as the server's string ("0.25"), if valid: 0 to 100,
 * at most two decimals. A leading "$" is allowed. */
export function parseAmount(text: string): string | null {
  const clean = text.trim().replace(/^\$/, '');
  if (!/^\d{1,3}(\.\d{1,2})?$/.test(clean)) return null;
  const n = Number(clean);
  return n <= MAX_ASK_FIRST_USD ? n.toFixed(2) : null;
}

/** What the amount means, in one line. */
export function askFirstText(amount: string, assistantName: string): string {
  if (Number(amount) === 0) return `${assistantName} asks before every reply that uses the model.`;
  return `${assistantName} asks before a reply that could cost more than $${amount}. The amount you confirm is a hard limit for that reply.`;
}

export function AskFirst({ assistantName }: { assistantName: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [spending, setSpending] = useState<Spending | null>(null);
  const [text, setText] = useState('');
  const [status, setStatus] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    call((api) => api.spending())
      .then((s) => {
        if (!active) return;
        setSpending(s);
        setText(s.confirm_above_usd);
      })
      .catch((err: unknown) => active && setStatus({ text: errorText(err), error: true }));
    return () => {
      active = false;
    };
  }, [call]);

  const value = parseAmount(text);
  const changed = spending !== null && value !== null && value !== spending.confirm_above_usd;

  async function save(next: string | null) {
    setBusy(true);
    setStatus(null);
    try {
      const s = await call((api) => api.setSpending(next));
      setSpending(s);
      setText(s.confirm_above_usd);
      setStatus({ text: 'Saved.', error: false });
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

  return (
    <View style={styles.box}>
      <Text style={{ color: t.text }}>Ask me first above (US dollars)</Text>
      <TextInput
        accessibilityLabel="Ask me first above (US dollars)"
        value={text}
        maxLength={7}
        keyboardType="decimal-pad"
        inputMode="decimal"
        onChangeText={setText}
        editable={spending !== null}
        style={[
          styles.input,
          {
            color: t.text,
            borderColor: value !== null || !text ? t.border : t.danger,
          },
        ]}
      />
      {spending && value !== null && <Text style={{ color: t.muted }}>{askFirstText(value, assistantName)}</Text>}
      {value === null && text.trim() !== '' && (
        <Text style={{ color: t.danger }}>{`An amount from 0 to ${MAX_ASK_FIRST_USD}, to the cent.`}</Text>
      )}
      <Button label="Save amount" disabled={busy || !changed} onPress={() => void save(value)} />
      {spending && !spending.is_default && (
        <Button label={`Use the default ($${spending.default_usd})`} disabled={busy} onPress={() => void save(null)} />
      )}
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
  input: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
    maxWidth: 120,
  },
});
