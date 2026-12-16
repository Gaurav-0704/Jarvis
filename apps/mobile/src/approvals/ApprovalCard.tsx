/**
 * One approval, the full card (#30; signed approvals from Phase 3 slice 4,
 * ADR 0022; Phase 12 slice 3, "Approval card rules").
 *
 * Above the buttons, without expanding anything: the risk in words, the
 * verifier result (D4) with its sources one tap away, the diff (every field
 * the executor will send, labelled), what will not happen, and when it
 * expires. The action id and target sit in a Details row under the diff.
 *
 * Approve asks for a passkey over that exact payload (unchanged). It is
 * enabled only once the whole card has been on screen, and at high risk
 * only after "I've read what will be sent" is ticked (D5). Reject is one
 * step and sends nothing. Approvals made before signed approvals existed are
 * records only: their buttons stay disabled. The redesign changes how an
 * approval looks, never what it authorises or how it is signed.
 */
import { useState } from 'react';
import type { LayoutChangeEvent, NativeScrollEvent, NativeSyntheticEvent } from 'react-native';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import type { Approval, ListOp } from '@/api/client';
import {
  diffFields,
  expiryText,
  riskText,
  verifierText,
  verifierTone,
  visible,
  wontHappen,
} from '@/approvals/diff';
import { VerificationSources } from '@/chat/VerificationBadge';
import { Button } from '@/components/Button';
import { Badge } from '@/components/Card';
import { formatDateTime, formatRangeIn } from '@/format';
import { opText } from '@/federation/Lists';
import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';

export const RISK_TONE = { low: 'ok', medium: 'warn', high: 'danger' } as const;

/** The high-risk confirm (D5): Approve stays disabled until it is ticked. */
export const CONFIRM_TEXT = "I've read what will be sent";

/** Why Approve is still disabled before the whole card was on screen. */
export const SEE_ALL = 'Scroll to the end of what will be sent first.';

/** How close to the end counts as "seen" (rounding on some screens). */
const END_SLACK = 8;

/** Why the buttons are disabled on a record-only approval. */
export const NOT_YET = "This request was recorded before signed approvals existed, so it can't run.";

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
      'New keys for your assistant. Every paired assistant gets a hand-over signed with the old key; nothing else is sent.',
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
  const high = a.risk === 'high';
  // The whole card has been on screen once (Approve comes after the diff).
  const [seen, setSeen] = useState(false);
  const [view, setView] = useState({ height: 0, content: 0 });
  const [confirmed, setConfirmed] = useState(false);
  if (!seen && view.height > 0 && view.content > 0 && view.content <= view.height + END_SLACK) {
    setSeen(true); // it all fits: nothing to scroll
  }

  function onLayout(e: LayoutChangeEvent) {
    const height = e.nativeEvent.layout.height;
    setView((v) => ({ ...v, height }));
  }
  function onScroll(e: NativeSyntheticEvent<NativeScrollEvent>) {
    const { contentOffset, layoutMeasurement, contentSize } = e.nativeEvent;
    if (contentOffset.y + layoutMeasurement.height >= contentSize.height - END_SLACK) setSeen(true);
  }

  const canApprove = live && !busy && seen && (!high || confirmed);
  const approveHint = !live
    ? NOT_YET
    : !seen
      ? SEE_ALL
      : high && !confirmed
        ? `Tick "${CONFIRM_TEXT}" first.`
        : 'Asks for your passkey';
  const fields = diffFields(a);

  return (
    <View style={styles.sheet} accessibilityLabel={`Approval: ${a.summary}`}>
      <ScrollView
        testID="approval-scroll"
        style={styles.scroll}
        contentContainerStyle={styles.content}
        onLayout={onLayout}
        onContentSizeChange={(_w, content) => setView((v) => ({ ...v, content }))}
        onScroll={onScroll}
        scrollEventThrottle={100}
      >
        <View style={styles.row}>
          <Badge label={riskText(a.risk)} tone={RISK_TONE[a.risk]} />
          {!pending && <Badge label={a.status} />}
        </View>
        <Text style={[type.title, { color: t.text }]} accessibilityRole="header">
          {a.summary}
        </Text>

        <View style={styles.row}>
          <Badge label={verifierText(a.verification)} tone={verifierTone(a.verification)} />
          {a.verification && <VerificationSources verification={a.verification} />}
        </View>

        {payloadLines(a)
          .map(visible)
          .map((line, i) => (
            <Text key={i} selectable style={[type.callout, { color: t.text }]}>
              {line}
            </Text>
          ))}

        <View
          style={[styles.diff, { backgroundColor: t.code }]}
          accessibilityLabel="What will be sent"
          testID="approval-diff"
        >
          {fields.map((f) => (
            <View key={f.key} style={styles.field}>
              <Text style={[type.micro, styles.mono, { color: t.codeText }]}>{f.label}</Text>
              {f.lines.map((line, i) => (
                <Text
                  key={i}
                  selectable
                  style={[type.caption, styles.mono, { color: t.codeAdd }]}
                  accessibilityLabel={`Added: ${line}`}
                >
                  {`+ ${line}`}
                </Text>
              ))}
            </View>
          ))}
          {fields.length === 0 && (
            <Text style={[type.caption, styles.mono, { color: t.codeText }]}>(nothing)</Text>
          )}
        </View>

        <Text style={[type.callout, { color: t.text, fontWeight: '600' }]}>{wontHappen(a)}</Text>
        <Text style={[type.caption, { color: t.muted }]}>
          {expiryText(a)} · requested {formatDateTime(a.created_at)}
        </Text>

        <View style={[styles.details, { borderColor: t.border }]} testID="approval-details">
          <Text style={[type.micro, { color: t.muted }]}>Details</Text>
          <Text selectable style={[type.caption, { color: t.muted }]}>
            Action: {a.action}
          </Text>
          <Text selectable style={[type.caption, { color: t.muted }]}>
            Target: {visible(a.target)}
          </Text>
        </View>

        {exec === 'refused' ? (
          <>
            <Text accessibilityRole="alert" style={{ color: t.danger }}>
              {refusedText(a.exec_error)}
            </Text>
            {onProposeAgain && a.exec_error && REPROPOSABLE.has(a.exec_error) && (
              <Button
                label="Propose again"
                tone="secondary"
                accessibilityHint="Makes a new request that needs your passkey again"
                disabled={busy}
                onPress={onProposeAgain}
              />
            )}
          </>
        ) : exec !== 'none' ? (
          <Text style={{ color: exec === 'failed' ? t.danger : t.muted }}>{EXEC_TEXT[exec]}</Text>
        ) : null}
      </ScrollView>

      {pending && (
        <View style={[styles.footer, { borderColor: t.border, backgroundColor: t.surface }]}>
          {high && live && (
            <Pressable
              accessibilityRole="checkbox"
              accessibilityState={{ checked: confirmed }}
              aria-checked={confirmed}
              accessibilityLabel={CONFIRM_TEXT}
              onPress={() => setConfirmed((c) => !c)}
              style={styles.confirm}
            >
              <View
                style={[
                  styles.box,
                  { borderColor: t.controlBorder },
                  confirmed && { backgroundColor: t.primary, borderColor: t.primary },
                ]}
              >
                {confirmed && <Text style={{ color: t.onPrimary, fontWeight: '700' }}>{'\u2713'}</Text>}
              </View>
              <Text style={[type.callout, { color: t.text }]}>{CONFIRM_TEXT}</Text>
            </Pressable>
          )}
          <View style={styles.buttons}>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Approve: ${a.summary}`}
              accessibilityHint={approveHint}
              accessibilityState={canApprove ? undefined : { disabled: true }}
              disabled={!canApprove}
              onPress={onApprove}
              style={[styles.approve, { backgroundColor: t.primary }, !canApprove && styles.off]}
            >
              <Text style={[type.label, { color: t.onPrimary }]}>Approve with passkey</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Reject: ${a.summary}`}
              accessibilityHint="Sends nothing"
              accessibilityState={!live || busy ? { disabled: true } : undefined}
              disabled={!live || busy}
              onPress={onReject}
              style={[
                styles.reject,
                { borderColor: t.controlBorder, backgroundColor: t.surface },
                (!live || busy) && styles.off,
              ]}
            >
              <Text style={[type.label, { color: t.text }]}>Reject</Text>
            </Pressable>
          </View>
          {!live && <Text style={[type.caption, { color: t.muted }]}>{NOT_YET}</Text>}
          {live && !seen && <Text style={[type.caption, { color: t.muted }]}>{SEE_ALL}</Text>}
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  sheet: { flex: 1, minHeight: 0 },
  scroll: { flex: 1 },
  content: { padding: space.lg, gap: space.sm },
  row: { flexDirection: 'row', gap: space.sm, flexWrap: 'wrap', alignItems: 'center' },
  diff: { borderRadius: radius.sm, padding: space.md, gap: space.sm },
  field: { gap: space.xxs },
  mono: { fontFamily: 'monospace' },
  details: { borderTopWidth: StyleSheet.hairlineWidth, paddingTop: space.sm, gap: space.xxs },
  footer: { borderTopWidth: StyleSheet.hairlineWidth, padding: space.lg, gap: space.sm },
  confirm: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: MIN_TARGET },
  box: {
    width: 24,
    height: 24,
    borderWidth: 2,
    borderRadius: 6,
    alignItems: 'center',
    justifyContent: 'center',
  },
  buttons: { flexDirection: 'row', gap: space.sm, flexWrap: 'wrap' },
  approve: {
    flexGrow: 1,
    minHeight: 52,
    borderRadius: radius.control,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: space.gutter,
  },
  reject: {
    minHeight: 52,
    minWidth: MIN_TARGET,
    borderWidth: 1,
    borderRadius: radius.control,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: space.gutter,
  },
  off: { opacity: 0.5 },
});
