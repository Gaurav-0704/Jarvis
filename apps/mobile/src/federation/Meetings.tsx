import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError, type FreeBusy, type Meeting } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { blockText } from '@/federation/FreeBusy';
import { useTheme } from '@/theme';

const QUARTER = 15 * 60 * 1000;
/** Times are offered from busy times received this recently (as the server checks). */
const FRESH = 24 * 60 * 60 * 1000;
/** Free times offered at once. */
export const SHOWN_SLOTS = 6;
export const LENGTHS = [30, 60] as const;
export const ASK_FIRST_NOTE =
  'Ask for their busy times first: a meeting time is picked from their latest answer.';
export const PROPOSED_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is asked until then.';
export const ANSWER_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is added or sent until then.';

const ERRORS: Record<string, string> = {
  federation_off: "Talking to other assistants isn't turned on for this instance.",
  not_active: 'This assistant is no longer paired.',
  ask_first: ASK_FIRST_NOTE,
  not_free: 'That time is no longer free in their latest busy times.',
  not_open: 'This request can no longer be answered.',
  already_sent: 'Already sent: it can only be answered now. You can message them.',
  bad_time: "That time can't be used.",
};

function failed(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.detail && ERRORS[err.detail]) return ERRORS[err.detail]!;
  if (err instanceof ApiError) return `${fallback} (${err.status}).`;
  return "Couldn't reach the server.";
}

/**
 * Free times of ``minutes`` in the peer's latest busy times: inside the
 * answer's window, touching no busy block, starting at least 15 minutes from
 * ``now`` on the half hour. Empty when there is no answer from the last day.
 */
export function freeSlots(
  latest: FreeBusy['latest'],
  minutes: number,
  now: number,
  count: number = SHOWN_SLOTS,
): [string, string][] {
  if (!latest || now - Date.parse(latest.received_at) > FRESH) return [];
  const length = minutes * 60 * 1000;
  const busy = latest.busy.map(([s, e]) => [Date.parse(s), Date.parse(e)] as const);
  const end = Date.parse(latest.end);
  const step = 2 * QUARTER;
  let t = Math.ceil(Math.max(Date.parse(latest.start), now + QUARTER) / step) * step;
  const out: [string, string][] = [];
  for (; t + length <= end && out.length < count; t += step) {
    const u = t + length;
    if (busy.every(([s, e]) => !(s < u && e > t))) {
      out.push([new Date(t).toISOString(), new Date(u).toISOString()]);
    }
  }
  return out;
}

/** What a meeting request stands at, in words. */
export function meetingStatus(m: Meeting): string {
  if (m.role === 'received') {
    if (m.status === 'held') return 'Accepted. On your calendar.';
    if (m.status === 'declined') return 'Declined.';
    if (m.status === 'answering') return 'Answering.';
    if (m.status === 'failed')
      return `Couldn't finish answering (${m.reason ?? 'error'}). Check your calendar and tell them yourself.`;
    return m.can_answer ? 'Waiting for your answer.' : 'Too late to answer.';
  }
  if (m.status === 'held') return 'Accepted. On your calendar.';
  if (m.status === 'accepted' || m.status === 'holding')
    return 'Accepted. Adding it to your calendar.';
  if (m.status === 'declined') return 'They declined.';
  if (m.status === 'cancelled') return m.reason === 'not_sent' ? 'Not sent.' : 'Cancelled.';
  if (m.status === 'failed') return `Accepted, but it couldn't be added to your calendar (${m.reason ?? 'error'}).`;
  if (m.sent) return 'Sent. Waiting for their answer.';
  if (m.approval_status === 'pending') return 'Waiting for your passkey in Approvals.';
  return 'Not sent.';
}

/**
 * Meetings with one paired assistant (Phase 10 slice 4d, D8). Asking picks a
 * free time from the peer's latest busy times; answering a request is
 * accept or decline. Each is a proposal signed in Approvals; a meeting
 * becomes a hold on each owner's own calendar, with no guests and no Google
 * invitation. This component never sends anything itself.
 */
export function MeetingsSection({ peerId, peerLabel }: { peerId: string; peerLabel: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [latest, setLatest] = useState<FreeBusy['latest']>(null);
  const [minutes, setMinutes] = useState<number>(LENGTHS[1]);
  const [note, setNote] = useState<string | null>(null);
  // When the busy times were loaded: free times are offered from then.
  const [loadedAt, setLoadedAt] = useState<number>(0);

  const fetchAll = useCallback(
    () =>
      Promise.all([
        call((api) => api.peerMeetings(peerId)),
        call((api) => api.peerFreeBusy(peerId)),
      ]),
    [call, peerId],
  );
  const load = useCallback(
    () =>
      fetchAll()
        .then(([got, fb]) => {
          setMeetings(got.meetings);
          setLatest(fb.latest);
          setLoadedAt(Date.now());
        })
        .catch((err: unknown) => setNote(failed(err, "Couldn't load meetings"))),
    [fetchAll],
  );

  useEffect(() => {
    let live = true;
    fetchAll()
      .then(([got, fb]) => {
        if (!live) return;
        setMeetings(got.meetings);
        setLatest(fb.latest);
        setLoadedAt(Date.now());
      })
      .catch((err: unknown) => {
        if (live) setNote(failed(err, "Couldn't load meetings"));
      });
    return () => {
      live = false;
    };
  }, [fetchAll]);

  async function act(fn: () => Promise<unknown>, done: string, fallback: string) {
    try {
      await fn();
      setNote(done);
      await load();
    } catch (err) {
      setNote(failed(err, fallback));
    }
  }

  const slots = freeSlots(latest, minutes, loadedAt);
  return (
    <View accessibilityLabel={`Meetings with ${peerLabel}`} style={styles.box}>
      <Text style={[styles.heading, { color: t.text }]}>Meetings</Text>
      {meetings.length === 0 ? (
        <Text style={{ color: t.muted }}>None yet.</Text>
      ) : (
        meetings.map((m) => (
          <View key={m.id} accessibilityLabel={`Meeting ${blockText(m.start, m.end)}`}>
            <Text style={{ color: t.text }}>
              {`${m.role === 'sent' ? 'You asked' : `${peerLabel} asked`}: ${blockText(m.start, m.end)}`}
            </Text>
            <Text style={{ color: t.muted }}>{`${meetingStatus(m)} (${m.ref})`}</Text>
            {m.role === 'sent' && m.status === 'open' && !m.sent && (
              <Button
                label="Cancel request"
                tone="danger"
                onPress={() =>
                  void act(
                    () => call((api) => api.cancelMeeting(m.id)),
                    'Cancelled. Nothing is sent.',
                    "Couldn't cancel",
                  )
                }
              />
            )}
            {m.role === 'received' && m.can_answer && (
              <View style={styles.row}>
                <Button
                  label="Accept"
                  onPress={() =>
                    void act(
                      () => call((api) => api.acceptMeeting(m.id)),
                      ANSWER_NOTE,
                      "Couldn't accept",
                    )
                  }
                />
                <Button
                  label="Decline"
                  tone="danger"
                  onPress={() =>
                    void act(
                      () => call((api) => api.declineMeeting(m.id)),
                      ANSWER_NOTE,
                      "Couldn't decline",
                    )
                  }
                />
              </View>
            )}
          </View>
        ))
      )}
      <Text style={[styles.heading, { color: t.text }]}>Ask to meet</Text>
      <View style={styles.row}>
        {LENGTHS.map((length) => (
          <Button
            key={length}
            label={`${length} minutes${length === minutes ? ' (chosen)' : ''}`}
            onPress={() => setMinutes(length)}
          />
        ))}
      </View>
      {slots.length === 0 ? (
        <Text style={{ color: t.muted }}>
          {latest ? 'No free times in their latest busy times.' : ASK_FIRST_NOTE}
        </Text>
      ) : (
        <View style={styles.row}>
          {slots.map(([s, e]) => (
            <Button
              key={s}
              label={blockText(s, e)}
              onPress={() =>
                void act(
                  () => call((api) => api.proposeMeeting(peerId, s, e)),
                  PROPOSED_NOTE,
                  "Couldn't ask",
                )
              }
            />
          ))}
        </View>
      )}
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
