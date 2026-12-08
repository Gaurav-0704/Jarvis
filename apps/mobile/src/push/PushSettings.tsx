import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { PushConfig, PushTestResult } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';

import { currentEnv, pushSupport, subscribe, unsubscribe } from './webPush';
import type { Env } from './webPush';

export const IOS_HELP =
  "On iPhone or iPad, notifications work only from the Home Screen app: tap Share, then 'Add to Home Screen', open the app from there and turn notifications on (iOS 16.4 or later).";

/** What the test button says, from what happened for this device. */
export function testMessage(r: PushTestResult): string {
  switch (r.this_device) {
    case 'sent':
      return "Sent. Your phone's push service accepted it for this device; it should appear in a few seconds.";
    case 'removed':
      return 'This device was no longer registered with its push service. Turn notifications on again.';
    case 'failed':
      return "This device's push service didn't accept it. Try again in a minute.";
    case 'none':
      return r.sent > 0 ? 'Sent to your other devices, not to this one.' : 'No device received it.';
    default:
      return r.sent > 0 ? 'Test notification sent.' : 'No device received it.';
  }
}

/** One line about the last delivery to this device. */
export function statusLine(c: PushConfig, now: Date = new Date()): string | null {
  if (!c.subscribed) return null;
  if (c.failing) return "The last notification to this device didn't go through. Send a test to check.";
  if (!c.last_delivered_at) return 'Nothing delivered to this device yet. Send a test to check.';
  const at = new Date(c.last_delivered_at);
  const sameDay = at.toDateString() === now.toDateString();
  const when = sameDay
    ? at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : at.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  return `Last delivered to this device: ${sameDay ? 'today, ' : ''}${when}.`;
}

export interface PushSettingsProps {
  /** Test seams. */
  env?: Env | null;
  browser?: { subscribe: typeof subscribe; unsubscribe: typeof unsubscribe };
}

/** Notifications section of Settings: web push for this device (#32). */
export function PushSettings({ env = currentEnv(), browser = { subscribe, unsubscribe } }: PushSettingsProps) {
  const t = useTheme();
  const { call, state } = useAuth();
  const owner = state.status === 'signedIn' ? state.me.user_id : '';
  const [config, setConfig] = useState<PushConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null);
  const support = pushSupport(env);

  useEffect(() => {
    let active = true;
    call((api) => api.pushConfig())
      .then((c) => active && setConfig(c))
      .catch(() => active && setNote({ text: "Couldn't load notification settings.", error: true }));
    return () => {
      active = false;
    };
  }, [call]);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setNote(null);
    try {
      setNote({ text: await action(), error: false });
    } catch (err) {
      const text =
        err instanceof ApiError
          ? err.status === 503
            ? 'Notifications are not set up on the server yet.'
            : `The server returned an error (${err.status}).`
          : err instanceof Error
            ? err.message
            : 'Something went wrong.';
      setNote({ text, error: true });
    } finally {
      setBusy(false);
    }
  }

  let body;
  if (support === 'ios-needs-home-screen') {
    body = <Text style={{ color: t.muted }}>{IOS_HELP}</Text>;
  } else if (support === 'unsupported') {
    body = <Text style={{ color: t.muted }}>This browser doesn&apos;t support web push notifications.</Text>;
  } else if (config && !config.public_key) {
    body = <Text style={{ color: t.muted }}>Notifications are not set up on the server yet.</Text>;
  } else if (config) {
    const key = config.public_key as string;
    body = (
      <View style={styles.row}>
        {config.subscribed ? (
          <>
            <Button
              label="Send test notification"
              disabled={busy}
              onPress={() =>
                run(async () => {
                  const r = await call((api) => api.pushTest());
                  const fresh = await call((api) => api.pushConfig({ fresh: true })).catch(() => null);
                  if (fresh) setConfig(fresh);
                  else if (r.this_device === 'removed') setConfig({ ...config, subscribed: false });
                  return testMessage(r);
                })
              }
            />
            <Button
              label="Turn off on this device"
              tone="danger"
              disabled={busy}
              onPress={() =>
                run(async () => {
                  // The server first: if it fails, nothing changed here, and
                  // the browser's subscription isn't left without its record.
                  await call((api) => api.deletePushSubscription());
                  await browser.unsubscribe();
                  setConfig({ ...config, subscribed: false });
                  return 'Notifications turned off on this device.';
                })
              }
            />
          </>
        ) : (
          <Button
            label="Turn on notifications"
            disabled={busy}
            onPress={() =>
              run(async () => {
                const sub = await browser.subscribe(key, owner);
                await call((api) => api.putPushSubscription(sub));
                setConfig({ ...config, subscribed: true });
                return 'Notifications are on for this device.';
              })
            }
          />
        )}
      </View>
    );
  }

  const status = support === 'supported' && config ? statusLine(config) : null;
  return (
    <View style={styles.box}>
      <Text style={{ color: t.muted }}>
        You get a short alert when something needs your approval. Alerts never include message content.
      </Text>
      {body}
      {status && (
        <Text accessibilityLabel="Notification status" style={{ color: config?.failing ? t.danger : t.muted }}>
          {status}
        </Text>
      )}
      {note && (
        <Text accessibilityRole={note.error ? 'alert' : 'text'} style={{ color: note.error ? t.danger : t.muted }}>
          {note.text}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 8 },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
});
