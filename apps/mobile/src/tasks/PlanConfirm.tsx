import { useCallback, useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { ApiError, type PlanConfirmation } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

/** What a refused "Go ahead" means, by the server's 409/404 detail. */
const REFUSED: Record<string, string> = {
  used: 'This was already confirmed.',
  other_turn: 'A newer message replaced this plan, so it was not run.',
  stale: 'This plan waited too long and expired. Post again to plan it afresh.',
  not_found: 'This plan is no longer waiting.',
};

/** "$0.53": the server sends USD strings to the cent. */
export function usd(amount: string): string {
  return `$${amount}`;
}

/**
 * A turn paused before it ran because its most possible model cost is above
 * the owner's ask-first amount (ADR 0043 D4, #419). "Go ahead" sends the
 * single-use id for this turn; the confirmed amount is a hard cap. "Not now"
 * only hides the card: nothing runs unless the owner confirms.
 */
export function PlanConfirm({ taskId, version }: { taskId: string; version: number }) {
  const t = useTheme();
  const { call } = useAuth();
  const [pending, setPending] = useState<PlanConfirmation | null>(null);
  const [hidden, setHidden] = useState<string | null>(null);
  const [status, setStatus] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      call((api) => api.taskConfirmation(taskId))
        .then((found) => {
          setPending(found ?? null);
          if (found) setStatus(null);
        })
        .catch((err: unknown) => setStatus({ text: errorText(err), error: true })),
    [call, taskId],
  );

  useEffect(() => {
    void load();
  }, [load, version]);
  useRefreshOnFocus(load);

  async function goAhead(row: PlanConfirmation) {
    setBusy(true);
    setStatus(null);
    try {
      await call((api) => api.confirmPlan(taskId, row.id));
      setPending(null);
      setStatus({
        text: `Running, within ${usd(row.estimate_usd)}.`,
        error: false,
      });
    } catch (err) {
      const known = err instanceof ApiError ? REFUSED[err.detail] : undefined;
      setPending(null);
      setStatus({
        text: known ?? errorText(err).replace("Couldn't load", "Couldn't confirm"),
        error: !known,
      });
      if (!known) await load();
    } finally {
      setBusy(false);
    }
  }

  const row = pending && pending.id !== hidden ? pending : null;
  if (!row && !status) return null;
  return (
    <View style={[styles.box, { borderColor: t.border }]}>
      {row && (
        <>
          <Text style={[styles.heading, { color: t.text }]}>Waiting for you</Text>
          <Text style={{ color: t.muted }}>
            {`This needs up to ${usd(row.estimate_usd)} of model budget, more than the ${usd(row.limit_usd)} you set for asking first. Nothing has run yet.`}
          </Text>
          <View style={styles.row}>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Go ahead, up to ${usd(row.estimate_usd)}`}
              disabled={busy}
              onPress={() => void goAhead(row)}
            >
              <Text style={{ color: t.primary, fontWeight: '600' }}>{`Go ahead (up to ${usd(row.estimate_usd)})`}</Text>
            </Pressable>
            <Pressable accessibilityRole="button" disabled={busy} onPress={() => setHidden(row.id)}>
              <Text style={{ color: t.muted, fontWeight: '600' }}>Not now</Text>
            </Pressable>
          </View>
        </>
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
  box: { gap: 6, padding: 12, borderBottomWidth: 1 },
  heading: { fontSize: 15, fontWeight: '700' },
  row: { flexDirection: 'row', gap: 16, marginTop: 4 },
});
