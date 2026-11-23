import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { PushConfig } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';

import { currentEnv, pushSupport, subscribe, unsubscribe } from './webPush';
import type { Env } from './webPush';

export const IOS_HELP =
  "On iPhone or iPad, notifications work only from the Home Screen app: tap Share, then 'Add to Home Screen', open the app from there and turn notifications on (iOS 16.4 or later).";

export interface PushSettingsProps {
  /** Test seams. */
  env?: Env | null;
  browser?: { subscribe: typeof subscribe; unsubscribe: typeof unsubscribe };
}

/** Notifications section of Settings: web push for this device (#32). */
export function PushSettings({ env = currentEnv(), browser = { subscribe, unsubscribe } }: PushSettingsProps) {
  const t = useTheme();
  const { call } = useAuth();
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
                  return r.sent > 0 ? 'Test notification sent.' : 'No device received it.';
                })
              }
            />
            <Button
              label="Turn off on this device"
              tone="danger"
              disabled={busy}
              onPress={() =>
                run(async () => {
                  await browser.unsubscribe();
                  await call((api) => api.deletePushSubscription());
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
                const sub = await browser.subscribe(key);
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

  return (
    <View style={styles.box}>
      <Text style={{ color: t.muted }}>
        You get a short alert when something needs your approval. Alerts never include message content.
      </Text>
      {body}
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
