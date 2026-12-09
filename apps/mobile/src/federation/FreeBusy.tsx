import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError, type FreeBusy } from '@/api/client';
import { clock } from '@/approvals/ApprovalCard';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';

/** Shown under "Your busy times" when nothing is shared yet. */
export const SHARE_NOTE =
  'Not shared. If you share, the assistant answers their questions with busy ' +
  'times only (no titles, places or attendees), under one approval you sign ' +
  'with your passkey and can stop at any time.';
export const ASKED_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is asked until then.';
/** Busy blocks shown at most; the rest are summed up. */
export const SHOWN_BLOCKS = 12;

const ERRORS: Record<string, string> = {
  federation_off: "Talking to other assistants isn't turned on for this instance.",
  not_active: 'This assistant is no longer paired.',
};

function failed(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.detail && ERRORS[err.detail]) return ERRORS[err.detail]!;
  if (err instanceof ApiError) return `${fallback} (${err.status}).`;
  return "Couldn't reach the server.";
}

/** A busy block in the device's local time, e.g. "Wed 9 Dec, 20:00 - Thu 10 Dec, 08:00". */
export function blockText(start: string, end: string): string {
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(undefined, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
  return `${fmt(start)} - ${fmt(end)}`;
}

/**
 * Free/busy with one paired assistant (Phase 10 slice 4c, D6, D7): what this
 * owner shares (a standing approval, signed once, stopped any time) and the
 * peer's latest answer, with where it came from. Asking is a proposal; this
 * component never sends anything itself.
 */
export function FreeBusySection({ peerId, peerLabel }: { peerId: string; peerLabel: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [state, setState] = useState<FreeBusy | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const fetchState = useCallback(() => call((api) => api.peerFreeBusy(peerId)), [call, peerId]);
  const load = useCallback(
    () =>
      fetchState()
        .then(setState)
        .catch((err: unknown) => setNote(failed(err, "Couldn't load free/busy"))),
    [fetchState],
  );

  useEffect(() => {
    let live = true;
    fetchState()
      .then((got) => {
        if (live) setState(got);
      })
      .catch((err: unknown) => {
        if (live) setNote(failed(err, "Couldn't load free/busy"));
      });
    return () => {
      live = false;
    };
  }, [fetchState]);

  async function act(fn: () => Promise<unknown>, done: string | null, fallback: string) {
    try {
      await fn();
      setNote(done);
      await load();
    } catch (err) {
      setNote(failed(err, fallback));
    }
  }

  const standing = state?.standing ?? null;
  const latest = state?.latest ?? null;
  return (
    <View accessibilityLabel={`Free/busy with ${peerLabel}`} style={styles.box}>
      <Text style={[styles.heading, { color: t.text }]}>Your busy times</Text>
      {standing ? (
        <Text style={{ color: t.text }}>
          {standing.status === 'approved'
            ? `Shared: busy times only, for the next ${standing.days} days, with ${clock(standing.day_start)}-${clock(standing.day_end)} as your day. At most ${standing.max_per_day} answers a day.`
            : 'Waiting for your passkey in Approvals.'}
        </Text>
      ) : (
        <Text style={{ color: t.muted }}>{SHARE_NOTE}</Text>
      )}
      {state && (
        <Text style={{ color: t.muted }}>
          {`Answered ${state.answered_today} in the last day` +
            (state.refused_today ? `, refused ${state.refused_today}.` : '.')}
        </Text>
      )}
      <View style={styles.row}>
        {standing ? (
          <Button
            label="Stop sharing"
            tone="danger"
            onPress={() =>
              void act(() => call((api) => api.stopFreeBusy(peerId)), 'Stopped.', "Couldn't stop")
            }
          />
        ) : (
          <Button
            label="Share busy times"
            onPress={() =>
              void act(
                () => call((api) => api.shareFreeBusy(peerId)),
                'Approval requested. Approve it in Approvals with your passkey; nothing is shared until then.',
                "Couldn't ask",
              )
            }
          />
        )}
      </View>
      <Text style={[styles.heading, { color: t.text }]}>Their busy times</Text>
      {latest ? (
        <View accessibilityLabel={`Busy times from ${peerLabel}`}>
          <Text style={{ color: t.muted }}>
            {`From ${peerLabel}, answered ${new Date(latest.received_at).toLocaleString()} (${latest.ref}).`}
          </Text>
          {latest.busy.length === 0 ? (
            <Text style={{ color: t.text }}>Free the whole time.</Text>
          ) : (
            latest.busy.slice(0, SHOWN_BLOCKS).map(([s, e]) => (
              <Text key={s} style={{ color: t.text }}>
                {blockText(s, e)}
              </Text>
            ))
          )}
          {latest.busy.length > SHOWN_BLOCKS && (
            <Text style={{ color: t.muted }}>
              {`and ${latest.busy.length - SHOWN_BLOCKS} more busy times.`}
            </Text>
          )}
        </View>
      ) : (
        <Text style={{ color: t.muted }}>None yet.</Text>
      )}
      <Button
        label="Ask for busy times"
        onPress={() =>
          void act(() => call((api) => api.askFreeBusy(peerId)), ASKED_NOTE, "Couldn't ask")
        }
      />
      {note && (
        <Text accessibilityRole="alert" style={{ color: t.text }}>
          {note}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6, marginTop: 8 },
  heading: { fontSize: 15, fontWeight: '600' },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
});
