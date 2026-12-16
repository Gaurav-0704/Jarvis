import { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import { EXISTING_PASSKEY_MESSAGE, isExistingPasskeyError } from '@/api/webauthn';
import { ThemedText as Text } from '@/components/ThemedText';
import { currentPhoneKind, type PhoneKind } from '@/offline/device';
import { NAME_CHARACTERS_MESSAGE, NameRefusedError } from '@/settings';
import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';

import { useAuth } from './AuthContext';

/** Used when the device name is left empty (#379). */
export const DEFAULT_LINK_DEVICE = 'Phone';

export const CLAIM_POLL_MS = 3000;

/** A link code from the QR code's URL (`#link=...`), if any. Only the
 * fragment is read: it never reaches a server. */
export function linkCodeFromHash(hash: string | undefined): string | null {
  if (!hash) return null;
  const params = new URLSearchParams(hash.replace(/^#/, ''));
  const code = params.get('link');
  return code && /^[A-Za-z0-9 -]{1,40}$/.test(code) ? code : null;
}

/** What the owner typed or pasted: a code, or the whole link from the
 * signed-in device (`https://…/app/#link=<code>`), from which only the code
 * is taken (#270: the iPhone Home Screen app can't be reached by scanning). */
export function linkCodeFromInput(text: string): string {
  const trimmed = text.trim();
  const at = trimmed.indexOf('#');
  if (at >= 0) return linkCodeFromHash(trimmed.slice(at)) ?? '';
  // Only something shaped like a code is sent, as from a link.
  return /^[A-Za-z0-9 -]{1,40}$/.test(trimmed) ? trimmed : '';
}

/** Shown in Safari on an iPhone: linking here signs in Safari only (#270). */
export const IOS_SAFARI_LINK_HINT =
  "You're in Safari. If you use the app from your Home Screen, link it there instead: open the Home Screen app, choose “I have a link code” and type this code. The Home Screen app keeps its own sign-in, separate from Safari.";

export function linkErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429) return 'Too many tries. Wait a few minutes, then try again.';
    if (err.status === 409 && err.detail === 'code_already_used') {
      return "This code was already used on another device. Don't confirm anything on your signed-in device: refuse any waiting device there, then start a new link.";
    }
    if (err.status === 401) {
      return 'That code was not accepted. A code works once, for 10 minutes. Ask for a new one on your signed-in device.';
    }
    return `The server returned an error (${err.status}).`;
  }
  // Only the options call's 422 is the name (#528): startLink marks it.
  if (err instanceof NameRefusedError) return NAME_CHARACTERS_MESSAGE;
  if (isExistingPasskeyError(err)) return EXISTING_PASSKEY_MESSAGE;
  if (err instanceof Error && err.name === 'NotAllowedError') {
    return 'The passkey prompt was cancelled or timed out. Ask for a new code and try again.';
  }
  return err instanceof Error ? err.message : 'Something went wrong.';
}

type Step =
  | { kind: 'enter' }
  | { kind: 'waiting'; linkId: string; match: string }
  | { kind: 'ended' }
  | { kind: 'added' };

/**
 * The new device's side of linking (#45): enter or scan the code, create a
 * passkey here, then wait while the owner compares the match string and
 * confirms on a device that is already signed in.
 */
export function LinkThisDevice({
  initialCode = '',
  phone = currentPhoneKind(),
}: {
  initialCode?: string;
  phone?: PhoneKind;
}) {
  const { startLink, claimLink } = useAuth();
  const t = useTheme();
  const [step, setStep] = useState<Step>({ kind: 'enter' });
  const [code, setCode] = useState(initialCode);
  // Empty, with the suggestion as a placeholder: a pre-filled value made
  // typing append to it ("PhoneQA Phone", #379).
  const [deviceName, setDeviceName] = useState('');
  const name = deviceName.trim() || DEFAULT_LINK_DEVICE;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (step.kind !== 'waiting') return;
    const tick = async () => {
      try {
        const result = await claimLink(step.linkId);
        if (result === 'ended') setStep({ kind: 'ended' });
        if (result === 'added') setStep({ kind: 'added' });
        // 'signed_in': the auth state changes and this screen goes away.
      } catch {
        // Retried on the next tick.
      }
    };
    timer.current = setInterval(() => void tick(), CLAIM_POLL_MS);
    return () => {
      if (timer.current) clearInterval(timer.current);
      timer.current = null;
    };
  }, [step, claimLink]);

  if (step.kind === 'waiting') {
    return (
      <View style={styles.form}>
        <Text accessibilityRole="alert">
          Now confirm on a device that is already signed in (Settings, Devices). Check that it shows
          the same number:
        </Text>
        <Text accessibilityLabel="Match number" style={[styles.match, { color: t.text }]}>
          {step.match}
        </Text>
        <ActivityIndicator accessibilityLabel="Waiting for confirmation" />
      </View>
    );
  }
  if (step.kind === 'added') {
    return (
      <View style={styles.form}>
        <Text accessibilityRole="alert">
          This device was added. Sign in with its passkey (Sign in, then Sign in with a passkey).
        </Text>
      </View>
    );
  }
  if (step.kind === 'ended') {
    return (
      <View style={styles.form}>
        <Text accessibilityRole="alert">
          The link was refused or expired. Nothing was added. Ask for a new code to try again.
        </Text>
        <Pressable accessibilityRole="button" style={[styles.button, { backgroundColor: t.primary }]} onPress={() => setStep({ kind: 'enter' })}>
          <Text style={[styles.buttonText, { color: t.onPrimary }]}>Enter a new code</Text>
        </Pressable>
      </View>
    );
  }

  const linkCode = linkCodeFromInput(code);
  const ready = linkCode && name;
  return (
    <View style={styles.form}>
      <Text>
        On a device that is already signed in, open Settings, Devices, Link a new device. Enter the
        code it shows, or paste its link, then create a passkey on this device.
      </Text>
      {phone === 'ios-safari' && (
        <Text accessibilityRole="alert" style={styles.hint}>
          {IOS_SAFARI_LINK_HINT}
        </Text>
      )}
      <TextInput
        accessibilityLabel="Link code or link"
        placeholder="XXXX-XXXX-XXXX or paste the link"
        placeholderTextColor={t.muted}
        autoCapitalize="characters"
        autoComplete="off"
        autoCorrect={false}
        value={code}
        maxLength={300}
        onChangeText={setCode}
        style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
      />
      <TextInput
        accessibilityLabel="Name for this device"
        placeholder={`Name for this device (${DEFAULT_LINK_DEVICE})`}
        value={deviceName}
        onChangeText={setDeviceName}
        maxLength={64}
        placeholderTextColor={t.muted}
        style={[styles.input, { color: t.text, borderColor: t.controlBorder }]}
      />
      <Pressable
        accessibilityRole="button"
        style={[styles.button, { backgroundColor: t.primary }, !ready && styles.disabled]}
        disabled={busy || !ready}
        onPress={async () => {
          setBusy(true);
          setError(null);
          try {
            const { linkId, match } = await startLink({ code: linkCode, deviceName: name });
            setCode(''); // spent: never kept once used
            setStep({ kind: 'waiting', linkId, match });
          } catch (err) {
            setError(linkErrorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <Text style={[styles.buttonText, { color: t.onPrimary }]}>Link this device</Text>
      </Pressable>
      {busy && <ActivityIndicator accessibilityLabel="Working" />}
      {error && (
        <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
          {error}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  form: { width: '100%', maxWidth: 360, gap: space.sm },
  input: { borderWidth: 1, borderRadius: radius.sm, padding: space.md, ...type.body },
  hint: { fontWeight: '600' },
  button: { borderRadius: radius.control, paddingVertical: space.md, paddingHorizontal: space.gutter },
  buttonText: { ...type.label, textAlign: 'center' },
  disabled: { opacity: 0.5 },
  error: {},
  match: { fontSize: 32, fontWeight: '700', letterSpacing: 4, textAlign: 'center' },
});
