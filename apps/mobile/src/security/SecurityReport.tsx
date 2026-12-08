import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import type { BackupSummary, SecurityFinding, SecurityReport as Report } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { formatDateTime } from '@/format';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { money } from '@/spend/SpendAndZone';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

/** Fixed text per finding kind. The server sends a kind, never text. */
export const FINDING_TEXT: Record<string, string> = {
  login_failures: 'Several failed sign-ins in a short time.',
  step_up_failures: 'Several failed passkey checks in a short time.',
  scope_blocks: 'Several requests were blocked for going outside a task.',
  recovery_used: 'A recovery code was used to sign in. Every other session was signed out.',
  recovery_failed: 'Someone tried a recovery code that was wrong.',
  passkey_added: 'A new passkey was added.',
  device_revoked: 'A device was removed.',
  kill_switch_off: 'The kill switch was turned off.',
  budget_stopped: 'Model calls stopped: the spend cap was reached.',
  audit_check_failed: 'The activity log check failed: it may have been changed.',
  self_audit_failed: 'The security self-audit found a problem with this server.',
  emergency_call_blocked:
    "An emergency call couldn't be placed: the emergency number or its approval needs setting up again.",
  backup_failed: 'The last backup failed (or its off-site copy did).',
  backup_stale: 'No recent backup: the last good one is too old, or none exists.',
  backup_suspect: 'The newest backup is much smaller than the ones kept. Was the database reset?',
};

const ADVICE = "If this wasn't you, revoke the device below, turn on the kill switch and check Activity.";

export function findingText(kind: string): string {
  return FINDING_TEXT[kind] ?? 'Something needs a look.';
}

/** Settings → Security (#146): the Guardian's findings and a summary. Read-only,
 * except marking a finding as seen. The Guardian never acts; the controls to act
 * (devices, kill switch) are the ones further down in Settings. */
export function SecurityReport({ version = 0 }: { version?: number } = {}) {
  const t = useTheme();
  const { call } = useAuth();
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      call((api) => api.securityReport())
        .then((r) => {
          setReport(r);
          setError(null);
        })
        .catch((err: unknown) => setError(errorText(err))),
    [call],
  );
  // ``version`` changes when a control further down changes what the
  // summary shows (the kill switch, #372): load it again.
  useEffect(() => {
    void load();
  }, [load, version]);
  useRefreshOnFocus(load);

  async function acknowledge(f: SecurityFinding) {
    setBusy(true);
    try {
      await call((api) => api.acknowledgeFinding(f.seq));
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  if (error) {
    return (
      <Text accessibilityRole="alert" style={{ color: t.danger }}>
        {error}
      </Text>
    );
  }
  if (!report) return <Text style={{ color: t.muted }}>Loading security report…</Text>;

  const open = report.findings.filter((f) => !f.acknowledged);
  const seen = report.findings.filter((f) => f.acknowledged);
  return (
    <View style={styles.box}>
      <Text style={{ color: report.audit_log_ok ? t.text : t.danger }}>
        {report.audit_log_ok
          ? `Activity log: verified (${report.audit_entries} entries).`
          : 'Activity log: the check failed. It may have been changed.'}
      </Text>
      <Text style={{ color: t.text }}>
        {`Devices: ${report.active_devices} · Sessions: ${report.active_sessions} · Recovery codes left: ${report.recovery_codes_left}`}
      </Text>
      <Text style={{ color: t.text }}>
        {`Model spend: today ${money(report.spent_today_usd, report.daily_limit_usd)}, this month ${money(report.spent_this_month_usd, report.monthly_limit_usd)}`}
      </Text>
      <Text style={{ color: report.kill_switch ? t.danger : t.text }}>
        {report.kill_switch ? 'Kill switch: on (agents are stopped).' : 'Kill switch: off.'}
      </Text>
      {open.length === 0 ? (
        <Text style={{ color: t.muted }}>No open findings.</Text>
      ) : (
        <>
          <Text style={{ color: t.text, fontWeight: '600' }}>{`Open findings: ${open.length}`}</Text>
          <Text style={{ color: t.muted }}>{ADVICE}</Text>
        </>
      )}
      {open.map((f) => (
        <View key={f.seq} style={styles.finding} accessibilityLabel={`Finding: ${findingText(f.kind)}`}>
          <Text style={{ color: f.severity === 'info' ? t.text : t.danger }}>
            {`${findingText(f.kind)}${f.count > 1 ? ` (at least ${f.count} times)` : ''}`}
          </Text>
          <Text style={{ color: t.muted }}>{`Noticed ${formatDateTime(f.ts)}`}</Text>
          <Button label="Mark as seen" disabled={busy} onPress={() => void acknowledge(f)} />
        </View>
      ))}
      {report.backup && <BackupLine backup={report.backup} />}
      {report.self_audit && (
        <View style={styles.finding} accessibilityLabel="Server self-audit">
          <Text style={{ color: report.self_audit.failed > 0 ? t.danger : t.text }}>
            {`Server self-audit: ${report.self_audit.passed} passed, ${report.self_audit.warned} warnings, ${report.self_audit.failed} failed`}
          </Text>
          {report.self_audit.failed_checks.map((c) => (
            <Text key={c} style={{ color: t.danger }}>{`Failed: ${c}`}</Text>
          ))}
          {report.self_audit.warned_checks.map((c) => (
            <Text key={c} style={{ color: t.muted }}>{`Warning: ${c}`}</Text>
          ))}
          <Text style={{ color: t.muted }}>
            {`Checked ${formatDateTime(report.self_audit.ts)}. For details, run the security self-audit command on the server.`}
          </Text>
        </View>
      )}
      {seen.length > 0 && (
        <Text style={{ color: t.muted }}>{`Seen in the last 30 days: ${seen.length}`}</Text>
      )}
    </View>
  );
}

/** Backups (#150): when the last good one was made and where copies go. */
export function backupText(b: BackupSummary): { text: string; bad: boolean } {
  if (!b.readable) return { text: 'Backups: the status file can’t be read.', bad: true };
  if (!b.last_success) return { text: 'Backups: no good backup yet.', bad: true };
  if (b.error === 'backup_suspect') {
    return {
      text: 'Backups: the newest is much smaller than the ones kept (was the database reset?). Old backups are being kept until you check.',
      bad: true,
    };
  }
  const offsite =
    b.offsite === 'ok'
      ? 'copied to the off-site folder (upload not checked)'
      : b.offsite === 'failed'
        ? 'copy to the off-site folder FAILED'
        : 'kept on this laptop only';
  const when = formatDateTime(b.last_success);
  return {
    text: `Backups: last good ${when}, ${offsite}.${b.stale ? ' This is too old.' : ''}`,
    bad: b.stale || b.offsite === 'failed' || b.ok === false,
  };
}

function BackupLine({ backup }: { backup: BackupSummary }) {
  const t = useTheme();
  const { text, bad } = backupText(backup);
  return <Text style={{ color: bad ? t.danger : t.text }}>{text}</Text>;
}

const styles = StyleSheet.create({
  box: { gap: 6 },
  finding: { gap: 4, paddingVertical: 4 },
});
