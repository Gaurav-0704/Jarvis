/**
 * One approval (#30; signed approvals from Phase 3 slice 4, ADR 0022).
 *
 * Shows exactly what would be created (the payload the owner signs), the
 * risk, and what the executor did afterwards. Approve asks for a passkey
 * over that exact content; Reject needs nothing more. Approvals made before
 * signed approvals existed are records only: their buttons stay disabled.
 */
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Approval, ListOp } from '@/api/client';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { formatDateTime, formatRangeIn } from '@/format';
import { opText } from '@/federation/Lists';
import { useTheme } from '@/theme';

const RISK_TONE = { low: 'ok', medium: 'warn', high: 'danger' } as const;

/** Why the buttons are disabled on a record-only approval. */
export const NOT_YET =
  "This request was recorded before signed approvals existed, so it can't run.";

const EXEC_TEXT: Record<string, string> = {
  executing: 'Running now…',
  executed: 'Done.',
  failed: "It didn't go through. Nothing was retried; propose it again to try once more.",
};

const REFUSED_TEXT: Record<string, string> = {
  kill_switch: 'Not run: the kill switch is on.',
  outbound_stopped: 'Not sent: outbound was stopped.',
  expired: 'Not run: the approval expired.',
  scope_missing: 'Not run: Google access for this was switched off.',
  not_connected: 'Not run: Gmail is not connected.',
  dlp_finding: 'Not run: it contained something sensitive.',
  device_revoked: 'Not run: the passkey that approved it was removed.',
  invalid_payload: 'Not run: the request was no longer valid.',
};

/** Refusals by a switch the owner can turn off again: these can be proposed
 * again (#370). Matches ``REPROPOSABLE`` in the core. */
export const REPROPOSABLE = new Set(['outbound_stopped', 'kill_switch']);

function refusedText(code: string | null | undefined): string {
  if (code && code.startsWith('rate_')) return 'Not run: too many actions for now (rate limit).';
  return (code && REFUSED_TEXT[code]) ?? 'Not run: the signed approval did not check out.';
}

/** Minutes from midnight as HH:MM. */
export function clock(minutes: unknown): string {
  const m = typeof minutes === 'number' ? minutes : 0;
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
}

/** What will be created, line by line (the diff the owner approves). */
export function payloadLines(a: Approval): string[] {
  const p = a.payload ?? {};
  if (a.action === 'email.draft.create') {
    return [
      `Gmail draft (not sent) to ${String(p.to ?? '')}`,
      `Subject: ${String(p.subject ?? '')}`,
      String(p.body ?? ''),
    ];
  }
  if (a.action === 'calendar.event.create') {
    return [
      `Event on your assistant's calendar: ${String(p.title ?? '')}`,
      `${formatRangeIn(String(p.start ?? ''), String(p.end ?? ''), String(p.time_zone ?? ''))} (${String(p.time_zone ?? '')})`,
      'No guests are invited.',
    ];
  }
  if (a.action === 'github.issue.create') {
    const labels = Array.isArray(p.labels) ? p.labels.map(String).join(', ') : '';
    return [
      `GitHub issue in ${String(p.repo ?? '')}. Nothing else on GitHub is touched.`,
      `Title: ${String(p.title ?? '')}`,
      `Labels: ${labels}`,
      String(p.body ?? ''),
    ];
  }
  if (a.action === 'web.fetch') {
    const urls = Array.isArray(p.urls) ? p.urls.map(String) : [];
    return [
      `Read ${urls.length} web page${urls.length === 1 ? '' : 's'} for research. Nothing is sent; links in them are not opened.`,
      ...urls.map((u) => `• ${u}`),
    ];
  }
  // Other assistants (Phase 10). The card shows everything that is sent,
  // in full: an approval must never hide part of what it authorises
  // (OpenClaw GHSA-xww8-gqvh-92x9 family, #450). The invite is a
  // credential and is never shown.
  if (a.action === 'federation.message') {
    return [
      'A message to one paired assistant, sealed so only it can read it. Nothing else is sent.',
      String(p.text ?? ''),
    ];
  }
  if (a.action === 'federation.pair') {
    return [
      "Sends your assistant's public keys, a new address for this pairing and the name below to the assistant that made the invite.",
      `Level: ${String(p.level ?? 'friend')}`,
      `Your name for it: ${p.name == null ? '(none)' : String(p.name)}`,
    ];
  }
  if (a.action === 'federation.accept') {
    return [
      'Accepts this pairing and tells the other assistant.',
      `Level: ${String(p.level ?? 'friend')}`,
      `Your name for it: ${p.name == null ? '(none)' : String(p.name)}`,
    ];
  }
  if (a.action === 'federation.unpair_notice') {
    return ['Tells the paired assistant the pairing is over, then unpairs. Nothing else is sent.'];
  }
  if (a.action === 'federation.key_rotation') {
    return [
      "New keys for your assistant. Every paired assistant gets a hand-over signed with the old key; nothing else is sent.",
    ];
  }
  if (a.action === 'federation.freebusy_query') {
    return ['Asks one paired assistant when its owner is busy. Nothing of yours is sent.'];
  }
  if (a.action === 'federation.freebusy_answer') {
    return [
      `Lets your assistant answer one paired assistant's free/busy questions: busy times only, for the next ${String(p.days ?? '')} days, with ${clock(p.day_start)}-${clock(p.day_end)} as your day.`,
      "No titles, places or attendees. Busy times come from your assistant's calendar, rounded to 15 minutes.",
      `At most ${String(p.max_per_day ?? '')} answers a day. Lasts a year. Stop it any time on the Assistants screen, without a passkey.`,
    ];
  }
  if (a.action === 'federation.meeting_request') {
    return [
      "Asks one paired assistant's owner to meet. Only the times are sent.",
      `If they accept: "${String(p.title ?? '')}" on your assistant's calendar, ${formatRangeIn(String(p.start ?? ''), String(p.end ?? ''), String(p.time_zone ?? ''))} (${String(p.time_zone ?? '')}).`,
      'No guests are invited and Google sends no invitation.',
    ];
  }
  if (a.action === 'federation.meeting_accept') {
    return [
      `Accepts a paired assistant's meeting: "${String(p.title ?? '')}" on your assistant's calendar, ${formatRangeIn(String(p.start ?? ''), String(p.end ?? ''), String(p.time_zone ?? ''))} (${String(p.time_zone ?? '')}).`,
      'Then tells their assistant yes. No guests are invited and Google sends no invitation.',
    ];
  }
  if (a.action === 'federation.meeting_decline') {
    return ["Tells one paired assistant no to its owner's meeting request. Nothing else is sent."];
  }
  if (a.action === 'federation.list_change' || a.action === 'federation.list_apply') {
    const ops = Array.isArray(p.ops) ? (p.ops as ListOp[]) : [];
    const lines = ops.map((op) => `- ${opText(op)}`);
    if (a.action === 'federation.list_change') {
      return [
        `Changes the list "${String(p.name ?? '')}" you share with one paired assistant:`,
        ...lines,
        'Sent to their assistant, then made on your copy. Their owner decides whether to apply it.',
      ];
    }
    return [
      `Applies a paired assistant's change to your list "${String(p.name ?? '')}":`,
      ...lines,
      'Only your copy changes. Nothing is sent.',
    ];
  }
  if (a.action === 'call.owner_verify') {
    return ['One phone call to your emergency number. It speaks a six-digit code; nothing else.'];
  }
  if (a.action === 'call.owner_test') {
    return ['One test call to your emergency number, with a fixed test message.'];
  }
  if (a.action === 'call.owner_emergency') {
    return [
      `Calls your emergency number when a serious security alert stays unanswered for ${String(p.wait_minutes ?? '')} minutes.`,
      `At most ${String(p.max_per_day ?? '')} calls a day, at least ${String(p.min_gap_minutes ?? '')} minutes apart. The call says only that there is an alert.`,
      'Lasts a year. Turn it off any time in Settings, without a passkey.',
    ];
  }
  return [];
}

export function ApprovalCard({
  approval: a,
  onApprove,
  onReject,
  onProposeAgain,
  busy = false,
}: {
  approval: Approval;
  onApprove?: () => void;
  onReject?: () => void;
  /** Shown on a refusal by a stop switch only. */
  onProposeAgain?: () => void;
  busy?: boolean;
}) {
  const t = useTheme();
  const pending = a.status === 'pending';
  const live = Boolean(a.executable && onApprove && onReject);
  const exec = a.exec_status ?? 'none';
  return (
    <Card accessibilityLabel={`Approval: ${a.summary}`}>
      <View style={styles.row}>
        <Badge label={`${a.risk} risk`} tone={RISK_TONE[a.risk]} />
        <Badge label={a.status} />
      </View>
      <CardTitle>{a.summary}</CardTitle>
      <CardMeta>Action: {a.action}</CardMeta>
      <CardMeta>Target: {a.target}</CardMeta>
      {payloadLines(a).map((line, i) => (
        <Text key={i} selectable style={{ color: t.text }}>
          {line}
        </Text>
      ))}
      <CardMeta>
        Requested {formatDateTime(a.created_at)}
        {a.expires_at ? ` · expires ${formatDateTime(a.expires_at)}` : ''}
      </CardMeta>
      {exec === 'refused' ? (
        <>
          <Text accessibilityRole="alert" style={{ color: t.danger }}>
            {refusedText(a.exec_error)}
          </Text>
          {onProposeAgain && a.exec_error && REPROPOSABLE.has(a.exec_error) && (
            <View style={styles.row}>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Propose again"
                accessibilityHint="Makes a new request that needs your passkey again"
                disabled={busy}
                onPress={onProposeAgain}
                style={[styles.button, { borderColor: t.border }, busy && styles.off]}
              >
                <Text style={{ color: t.text }}>Propose again</Text>
              </Pressable>
            </View>
          )}
        </>
      ) : exec !== 'none' ? (
        <Text style={{ color: exec === 'failed' ? t.danger : t.muted }}>{EXEC_TEXT[exec]}</Text>
      ) : null}
      {pending && (
        <>
          <View style={styles.row}>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Approve: ${a.summary}`}
              accessibilityHint={live ? 'Asks for your passkey' : NOT_YET}
              disabled={!live || busy}
              onPress={onApprove}
              style={[styles.button, { borderColor: t.border }, (!live || busy) && styles.off]}
            >
              <Text style={{ color: live ? t.text : t.muted }}>Approve</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Reject: ${a.summary}`}
              disabled={!live || busy}
              onPress={onReject}
              style={[styles.button, { borderColor: t.border }, (!live || busy) && styles.off]}
            >
              <Text style={{ color: live ? t.text : t.muted }}>Reject</Text>
            </Pressable>
          </View>
          {!live && <Text style={{ color: t.muted, fontSize: 12 }}>{NOT_YET}</Text>}
        </>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
  button: { borderWidth: 1, borderRadius: 8, paddingHorizontal: 14, paddingVertical: 8 },
  off: { opacity: 0.6 },
});
