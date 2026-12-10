/**
 * Settings card for the Google connection: Gmail read, plus optional drafts
 * and the assistant's calendar (#161, #164). Labels follow the grant (#375).
 *
 * Connect needs a passkey check (step-up, handled by `call`) and then opens
 * Google's consent page in this tab. Only a URL the core built for Google's
 * consent page is ever opened (`isGoogleConsentUrl`); nothing from email or
 * any other content is. Disconnect asks once more, then deletes everything
 * synced from Google and shows the deletion receipt.
 */
import { useCallback, useEffect, useState } from 'react';
import { Platform, StyleSheet, Switch, Text, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { DeletionReceipt, GoogleStatus } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { formatDateTime } from '@/format';
import { accessSentence } from '@/google/access';
import { onEmailChecked } from '@/google/emailCheck';
import { useTheme } from '@/theme';

const CONSENT_PREFIX = 'https://accounts.google.com/o/oauth2/v2/auth?';

/** Whether `url` is Google's consent page and nothing else. */
export function isGoogleConsentUrl(url: string): boolean {
  return url.startsWith(CONSENT_PREFIX) && !/[\s<>"']/.test(url);
}

/** Leave the app for Google's consent page (web). Tests replace it. */
export function openConsentPage(url: string): void {
  if (!isGoogleConsentUrl(url)) throw new Error('Not a Google consent page.');
  window.location.assign(url);
}

/** What the last sync's outcome adds to the status line (#177); nothing when it went fine. */
function syncNote(outcome: string | null): string {
  if (outcome === 'partial') return ' Some emails couldn’t be fetched; the next check tries them again.';
  if (outcome === 'error') return ' The last check couldn’t reach Gmail; it will try again.';
  return '';
}

function messageFor(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return 'That needs a fresh passkey check. Try again.';
    if (err.detail === 'google_not_configured') {
      return 'Google isn’t set up on this server yet (the OAuth client is missing).';
    }
    if (err.detail === 'not_connected') return 'Gmail isn’t connected.';
    return `The server returned an error (${err.status}).`;
  }
  if (err instanceof Error && err.name === 'NotAllowedError') return 'The passkey prompt was cancelled.';
  return err instanceof Error ? err.message : 'Something went wrong.';
}

const COUNT_LABELS: Record<string, string> = {
  brief_messages_redacted: 'messages with email lines removed',
  inbox_suggestions: 'reminders and suggestions made from your email (accepted ones too)',
  email_messages: 'emails',
  email_items: 'items found in emails',
  checklist_items: 'checklist lines',
  oauth_states: 'pending sign-ins',
  jobs: 'queued jobs',
  tokens: 'stored grant',
};

export function receiptSummary(r: DeletionReceipt): string {
  const parts = Object.entries(r.counts).map(([k, n]) => `${n} ${COUNT_LABELS[k] ?? k}`);
  const revoked = {
    revoked: 'Google confirmed the access was revoked.',
    failed: 'Google didn’t confirm the revocation; remove access at myaccount.google.com.',
    not_configured: 'Google wasn’t asked to revoke (no OAuth client on this server).',
  }[r.revocation];
  return `Deleted ${parts.join(', ')}. ${revoked}`;
}

export function GoogleSettings({ open = openConsentPage }: { open?: (url: string) => void }) {
  const t = useTheme();
  const { call } = useAuth();
  const [status, setStatus] = useState<GoogleStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [receipt, setReceipt] = useState<DeletionReceipt | null>(null);

  const fetchStatus = useCallback(() => call((api) => api.googleStatus()), [call]);

  useEffect(() => {
    let active = true;
    fetchStatus()
      .then((s) => active && setStatus(s))
      .catch((err: unknown) => active && setError(messageFor(err)));
    return () => {
      active = false;
    };
  }, [fetchStatus]);

  // A finished email check changes the counts and last sync (#371).
  useEffect(() => {
    let active = true; // a fetch still in flight after unmount sets nothing
    const off = onEmailChecked(() => {
      fetchStatus()
        .then((s) => active && setStatus(s))
        .catch(() => undefined); // keep what's shown; the next open reloads
    });
    return () => {
      active = false;
      off();
    };
  }, [fetchStatus]);

  async function connect(choice: { drafts?: boolean; calendar?: boolean } = {}) {
    setBusy(true);
    setError(null);
    try {
      const { authorization_url: url } = await call((api) => api.googleConnect(choice));
      open(url);
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      const done = await call((api) => api.googleDisconnect());
      setReceipt(done);
      setConfirming(false);
      setStatus(await fetchStatus());
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  const connected = status?.connected ?? false;
  return (
    <View style={styles.wrap}>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      {status && !connected && (
        <>
          <Text style={{ color: t.text }}>
            Not connected. Connecting gives read-only access to your Gmail: it can never send,
            delete or change mail.
          </Text>
          {Platform.OS === 'web' ? (
            <Button
              label="Connect Gmail (read-only)"
              disabled={busy || !status.configured}
              onPress={() => void connect({})}
            />
          ) : (
            <Text style={{ color: t.muted }}>Connect from the web app for now.</Text>
          )}
          {!status.configured && (
            <Text style={{ color: t.muted }}>
              Google isn’t set up on this server yet (the OAuth client is missing).
            </Text>
          )}
        </>
      )}
      {status && connected && (
        <Card>
          <CardTitle>{status.account}</CardTitle>
          <CardMeta>
            {status.status === 'needs_reconnect'
              ? 'Google no longer accepts this connection. Disconnect, then connect again.'
              : `${accessSentence(status)} ${status.emails} emails synced, ${status.open_items} open items.` +
                (status.last_sync_at ? ` Last sync ${formatDateTime(status.last_sync_at)}.` : '') +
                syncNote(status.last_sync_outcome)}
          </CardMeta>
          {status.status === 'active' && Platform.OS === 'web' && (
            <View style={styles.wrap}>
              <View style={styles.row}>
                <Text style={{ color: t.text, flex: 1 }}>
                  Let the assistant create Gmail drafts (never sent; each needs your approval)
                </Text>
                <Switch
                  accessibilityLabel="Gmail drafts"
                  value={Boolean(status.drafts_enabled)}
                  disabled={busy}
                  onValueChange={(on) =>
                    void connect({ drafts: on, calendar: Boolean(status.calendar_enabled) })
                  }
                />
              </View>
              <View style={styles.row}>
                <Text style={{ color: t.text, flex: 1 }}>
                  Let the assistant add events to its own calendar (no guests; each needs your
                  approval)
                </Text>
                <Switch
                  accessibilityLabel="Assistant calendar"
                  value={Boolean(status.calendar_enabled)}
                  disabled={busy}
                  onValueChange={(on) =>
                    void connect({ drafts: Boolean(status.drafts_enabled), calendar: on })
                  }
                />
              </View>
              <CardMeta>Changing these asks Google again for exactly what you allow.</CardMeta>
            </View>
          )}
          {confirming ? (
            <View style={styles.wrap}>
              <Text accessibilityRole="alert" style={{ color: t.text }}>
                This deletes every email, item and checklist line synced from Gmail, removes
                those lines from briefs already posted, and asks Google to revoke access. It
                can’t be undone.
              </Text>
              <Button
                label="Yes, disconnect and delete"
                tone="danger"
                disabled={busy}
                onPress={() => void disconnect()}
              />
              <Button label="Cancel" disabled={busy} onPress={() => setConfirming(false)} />
            </View>
          ) : (
            <Button
              label="Disconnect Gmail"
              tone="danger"
              disabled={busy}
              onPress={() => setConfirming(true)}
            />
          )}
        </Card>
      )}
      {receipt && (
        <Card>
          <CardTitle>Deletion receipt</CardTitle>
          <Text style={{ color: t.text }}>{receiptSummary(receipt)}</Text>
          <CardMeta>
            {formatDateTime(receipt.created_at)} · activity log entry #{receipt.audit_seq}
          </CardMeta>
        </Card>
      )}
      {!receipt && status && status.receipts.length > 0 && (
        <CardMeta>
          Last disconnect {formatDateTime(status.receipts[0]!.created_at)}:{' '}
          {receiptSummary(status.receipts[0]!)}
        </CardMeta>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { gap: 8 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8 },
});
