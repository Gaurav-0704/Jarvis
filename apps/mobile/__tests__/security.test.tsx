import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import type { ApiClient, Me, SecurityReport as Report } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { FINDING_TEXT, SecurityReport, backupText, findingText } from '@/security/SecurityReport';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd1' };

function report(overrides: Partial<Report> = {}): Report {
  return {
    findings: [],
    open_findings: 0,
    active_devices: 2,
    active_sessions: 1,
    recovery_codes_left: 9,
    audit_log_ok: true,
    audit_entries: 42,
    kill_switch: false,
    self_audit: null,
    spent_today_usd: '0.5',
    daily_limit_usd: '5',
    spent_this_month_usd: '3',
    monthly_limit_usd: '20',
    backup: null,
    ...overrides,
  };
}

async function mount(api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...api,
  };
  const passkeys = { create: jest.fn(), get: jest.fn() };
  await render(
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      <SecurityReport />
    </AuthProvider>,
  );
  return client;
}

describe('security report (#146)', () => {
  it('has fixed text for every finding kind the monitor raises', () => {
    for (const kind of [
      'login_failures', 'step_up_failures', 'scope_blocks', 'recovery_used', 'recovery_failed',
      'passkey_added', 'device_revoked', 'kill_switch_off', 'budget_stopped',
      'audit_check_failed', 'self_audit_failed', 'backup_failed', 'backup_stale',
      'backup_suspect', 'emergency_call_blocked',
    ]) {
      expect(FINDING_TEXT[kind]).toBeTruthy();
    }
    // An unknown kind shows a generic line, never the raw value.
    expect(findingText('<script>')).toBe('Something needs a look.');
  });

  it('shows the summary and no open findings', async () => {
    await mount({ securityReport: jest.fn(async () => report()) });
    await waitFor(() => expect(screen.getByText('Activity log: verified (42 entries).')).toBeTruthy());
    expect(screen.getByText('Devices: 2 · Sessions: 1 · Recovery codes left: 9')).toBeTruthy();
    expect(screen.getByText('No open findings.')).toBeTruthy();
    expect(screen.getByText('Model spend: today $0.50 of $5.00, this month $3.00 of $20.00')).toBeTruthy();
  });

  it('shows an open finding and marks it as seen', async () => {
    const finding = {
      seq: 7, ts: '2026-12-05T10:00:00Z', kind: 'login_failures', severity: 'warning',
      count: 5, acknowledged: false,
    };
    const securityReport = jest
      .fn()
      .mockResolvedValueOnce(report({ findings: [finding], open_findings: 1 }))
      .mockResolvedValue(report({ findings: [{ ...finding, acknowledged: true }] }));
    const acknowledgeFinding = jest.fn(async () => undefined);
    await mount({ securityReport, acknowledgeFinding });
    await waitFor(() =>
      expect(screen.getByText('Several failed sign-ins in a short time. (at least 5 times)')).toBeTruthy(),
    );
    expect(screen.getByText('Open findings: 1')).toBeTruthy();
    fireEvent.press(screen.getByLabelText('Mark as seen'));
    await waitFor(() => expect(acknowledgeFinding).toHaveBeenCalledWith(7));
    await waitFor(() => expect(screen.getByText('Seen in the last 30 days: 1')).toBeTruthy());
    expect(screen.getByText('No open findings.')).toBeTruthy();
  });

  it('warns when the activity log check failed or the kill switch is on', async () => {
    await mount({
      securityReport: jest.fn(async () => report({ audit_log_ok: false, kill_switch: true })),
    });
    await waitFor(() =>
      expect(screen.getByText('Activity log: the check failed. It may have been changed.')).toBeTruthy(),
    );
    expect(screen.getByText('Kill switch: on (agents are stopped).')).toBeTruthy();
  });

  it('shows the server self-audit to the account that set the server up', async () => {
    await mount({
      securityReport: jest.fn(async () =>
        report({
          self_audit: {
            ts: '2026-12-05T08:00:00Z', passed: 20, warned: 1, failed: 1, skipped: 2,
            failed_checks: ['database.app_role'], warned_checks: ['database.bootstrap_token'],
          },
        }),
      ),
    });
    await waitFor(() =>
      expect(screen.getByText('Server self-audit: 20 passed, 1 warnings, 1 failed')).toBeTruthy(),
    );
    expect(screen.getByText('Failed: database.app_role')).toBeTruthy();
    expect(screen.getByText('Warning: database.bootstrap_token')).toBeTruthy();
  });

  it('shows no self-audit block when the server sends none', async () => {
    await mount({ securityReport: jest.fn(async () => report()) });
    await waitFor(() => expect(screen.getByText('No open findings.')).toBeTruthy());
    expect(screen.queryByLabelText('Server self-audit')).toBeNull();
  });

  it('shows the backup state, and warns when it is old or off-site failed', () => {
    const base = {
      readable: true, last_attempt: '2026-12-05T03:00:00Z', ok: true, error: null,
      last_success: '2026-12-05T03:00:00Z', offsite: 'off', last_offsite_success: null,
      kept: 7, stale: false,
    };
    expect(backupText(base).text).toContain('kept on this laptop only');
    expect(backupText(base).bad).toBe(false);
    expect(backupText({ ...base, offsite: 'ok' }).text).toContain(
      'copied to the off-site folder (upload not checked)',
    );
    expect(backupText({ ...base, error: 'backup_suspect' }).bad).toBe(true);
    expect(backupText({ ...base, offsite: 'failed' }).bad).toBe(true);
    expect(backupText({ ...base, stale: true }).text).toContain('too old');
    expect(backupText({ ...base, last_success: null }).text).toBe('Backups: no good backup yet.');
    expect(backupText({ ...base, readable: false }).bad).toBe(true);
  });
});
