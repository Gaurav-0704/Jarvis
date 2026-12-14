import { useEffect, useRef, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';

import { ApiError, type LinkStart, type LinkStatus } from '@/api/client';
import { Button } from '@/components/Button';
import { appBasePath } from '@/config';
import { useTheme } from '@/theme';

import { useAuth } from './AuthContext';
import { QrCode } from './QrCode';

export const POLL_MS = 3000;

/** Where the new device opens the app with the code (in the fragment, so it
 * never reaches a server log or a Referer). */
export function linkUrl(origin: string, code: string): string {
  return `${origin}${appBasePath()}/#link=${encodeURIComponent(code)}`;
}

/** What the owner reads at each step. The device name is untrusted text,
 * so it only ever appears inside quotes as a name. */
export function linkMessage(s: LinkStatus | null): string {
  if (!s) return '';
  switch (s.status) {
    case 'open':
      return 'Waiting for the new device to enter the code.';
    case 'redeemed':
      return `"${s.device_name ?? ''}" is creating its passkey.`;
    case 'verified':
      return `"${s.device_name ?? ''}" wants to link. Type the six-digit number your new device shows. Only confirm if you started this link and that number is on your new device.`;
    case 'confirmed':
      return 'Added. The new device signs in by itself; if it was closed, it signs in with its passkey.';
    case 'claimed':
      return 'Linked. The new device is signed in.';
    case 'rejected':
    case 'cancelled':
      return 'This link was refused or replaced. Nothing was added.';
    case 'failed':
      return "This link is closed: too many wrong tries, or the code was used on two devices. Don't confirm anything; start a new link.";
    case 'expired':
      return 'The code expired. Start a new link.';
  }
}

export const wrongNumberMessage =
  "That number doesn't match the new device. Check it again; after three wrong tries the link closes. If your new device shows no number, refuse.";

const ENDED = new Set(['confirmed', 'claimed', 'rejected', 'cancelled', 'failed', 'expired']);

/**
 * Settings → Devices → Link a new device (#45). Needs a passkey check to
 * start and to confirm. The code is shown once (QR and typed). The owner
 * confirms only by typing the number the new device shows: this screen is
 * never sent it, so a device that never got a number can't be confirmed.
 */
export function LinkDevice({ onLinked }: { onLinked?: () => void }) {
  const { call } = useAuth();
  const t = useTheme();
  const [link, setLink] = useState<LinkStart | null>(null);
  const [status, setStatus] = useState<LinkStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [typed, setTyped] = useState('');
  // The latest callbacks, read by the poll without restarting it. A parent
  // that passes a new inline onLinked on every render (Settings does) must
  // not restart the poll: that restart polled at once, a finished link
  // called onLinked again, the parent reloaded and re-rendered, and the
  // loop sent dozens of requests a second (#606).
  const onLinkedRef = useRef(onLinked);
  const callRef = useRef(call);
  useEffect(() => {
    onLinkedRef.current = onLinked;
    callRef.current = call;
  }, [onLinked, call]);

  // One poll every POLL_MS for this link, never overlapping, stopped for
  // good once the link ends (onLinked fires once) or the screen leaves it.
  useEffect(() => {
    if (!link) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const poll = async () => {
      let s: LinkStatus | null = null;
      try {
        s = await callRef.current((api) => api.linkStatus(link.link_id));
      } catch {
        // A missed poll is retried on the next tick.
      }
      if (stopped) return;
      if (s) {
        setStatus(s);
        if (ENDED.has(s.status)) {
          stopped = true;
          if (s.status === 'confirmed' || s.status === 'claimed') onLinkedRef.current?.();
          return;
        }
      }
      timer = setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [link]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError("This link is no longer waiting. Don't confirm anything; start a new one.");
      } else if (err instanceof ApiError && err.status === 400 && err.detail === 'match_wrong') {
        setError(wrongNumberMessage);
      } else {
        setError(err instanceof Error ? err.message : 'Something went wrong.');
      }
    } finally {
      setBusy(false);
    }
  }

  if (!link) {
    return (
      <View style={styles.box}>
        <Text style={{ color: t.muted }}>
          Step 1: confirm it&apos;s you. Step 2: on the new device, open this app and choose &quot;I have a link
          code&quot;, or scan the QR code. You confirm the new device here before it gets in. For an iPhone
          Home Screen app, type the code in that app: scanning opens Safari, which keeps its own sign-in.
        </Text>
        <Button
          label="Link a new device"
          disabled={busy}
          onPress={() =>
            run(async () => {
              setStatus(null);
              setLink(await call((api) => api.linkStart()));
            })
          }
        />
        {error && <Text accessibilityRole="alert">{error}</Text>}
      </View>
    );
  }

  // Native has a `window` without `location` (the QR link is for the web app).
  const origin = typeof window === 'undefined' ? '' : (window.location?.origin ?? '');
  const waiting = status?.status === 'verified';
  const ended = status ? ENDED.has(status.status) : false;
  return (
    <View style={styles.box}>
      {!ended && (
        <>
          <QrCode text={linkUrl(origin, link.code)} label="QR code to link a new device" />
          <Text style={{ color: t.text }}>
            Or type this code on the new device (valid 10 minutes, once):
          </Text>
          <Text selectable accessibilityLabel="Link code" style={[styles.code, { color: t.text }]}>
            {link.code}
          </Text>
        </>
      )}
      <Text accessibilityRole="alert" style={{ color: t.text }}>
        {linkMessage(status)}
      </Text>
      {waiting && (
        <View style={styles.row}>
          <TextInput
            accessibilityLabel="Number shown on the new device"
            placeholder="6-digit number"
            placeholderTextColor={t.muted}
            keyboardType="number-pad"
            autoComplete="off"
            maxLength={7}
            value={typed}
            onChangeText={setTyped}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <Button
            label="Confirm new device"
            disabled={busy || typed.replace(/\D/g, '').length !== 6}
            onPress={() =>
              run(async () => {
                await call((api) => api.linkConfirm(link.link_id, typed));
                setTyped('');
              })
            }
          />
          <Button
            label="Refuse"
            tone="danger"
            disabled={busy}
            onPress={() => run(() => call((api) => api.linkRefuse(link.link_id)))}
          />
        </View>
      )}
      {!waiting && !ended && (
        <Button
          label="Cancel"
          disabled={busy}
          onPress={() => run(() => call((api) => api.linkRefuse(link.link_id)))}
        />
      )}
      {ended && <Button label="Done" onPress={() => setLink(null)} />}
      {error && <Text accessibilityRole="alert">{error}</Text>}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 8 },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
  code: { fontSize: 24, fontFamily: 'monospace', letterSpacing: 2 },
  input: { borderWidth: 1, borderRadius: 8, padding: 10, minWidth: 140 },
});
