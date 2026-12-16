/**
 * One synced email, as the owner would see it (ADR 0014): the visible text
 * the converter kept, plain text only. Links are not clickable and no image
 * is loaded. Flags say what was removed.
 */
import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import { usePageTitle } from '@/pageTitle';
import { ApiError } from '@/api/client';
import type { EmailView } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { itemLine } from '@/emailItems';
import { formatDateTime } from '@/format';
import { onEmailChecked } from '@/google/emailCheck';
import { appHref } from '@/navigation';
import { useTheme } from '@/theme';
import { radius, space } from '@/themeTokens';
import { errorText } from '@/usePaged';

const FLAG_TEXT: Record<string, string> = {
  hidden_text: 'Hidden text was removed.',
  suspect: 'Text with unclear styling was removed.',
  plain_mismatch: 'The plain-text version said more than what is shown.',
  external_styles: 'It links a stylesheet that wasn’t loaded; it may look different in Gmail.',
  suspicious_links: 'Some links look deceptive. Links are never opened from here.',
};

/** What a closed item says instead of "Found by the inbox reader" (#160). */
const ITEM_STATUS: Record<string, string> = {
  done: 'Done. Off your checklist.',
  dismissed: 'Dismissed. Off your checklist.',
};

export { itemLine };

export default function EmailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const t = useTheme();
  const back = useBackFallback('/inbox'); // with no history, Back opens the Inbox (#380)
  usePageTitle('Email'); // generic: no personal data in the browser tab (#382)
  const { call } = useAuth();
  const router = useRouter();
  const [email, setEmail] = useState<EmailView | null>(null);
  const [features, setFeatures] = useState({ drafts: false, calendar: false });
  const [error, setError] = useState<string | null>(null);
  const [reply, setReply] = useState('');
  // The last proposal's notice, and the item it was proposed from (null for
  // a reply draft): closing that item expires the proposal, so only then is
  // the notice cleared (#582).
  const [notice, setNotice] = useState<{ text: string; itemId: string | null } | null>(null);
  const clearNoticeFor = (itemId: string) => setNotice((n) => (n?.itemId === itemId ? null : n));
  const [closeNote, setCloseNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    call((api) => api.email(id))
      .then((e) => active && setEmail(e))
      .catch((err: unknown) => active && setError(errorText(err)));
    call((api) => api.googleStatus())
      .then(
        (s) =>
          active &&
          setFeatures({ drafts: Boolean(s.drafts_enabled), calendar: Boolean(s.calendar_enabled) }),
      )
      .catch(() => undefined);
    // A finished email check may have read this email (#371).
    const off = onEmailChecked(() => {
      call((api) => api.email(id))
        .then((e) => active && setEmail(e))
        .catch(() => undefined); // keep what's shown
    });
    return () => {
      active = false;
      off();
    };
  }, [call, id]);

  /** Mark an item done or dismiss it (#160); it leaves the checklist and nudges. */
  async function close(itemId: string, how: 'done' | 'dismiss') {
    setBusy(true);
    setCloseNote(null);
    try {
      const updated = await call((api) => api.closeEmailItem(itemId, how));
      setEmail((e) => e && { ...e, items: e.items.map((i) => (i.id === updated.id ? updated : i)) });
      clearNoticeFor(itemId); // its waiting proposal was just expired (#582)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Already closed (a lost response, or another device): its waiting
        // proposal was expired too. Show the email as it is now.
        clearNoticeFor(itemId);
        try {
          setEmail(await call((api) => api.email(id)));
          setCloseNote('This item was already closed. Showing it as it is now.');
        } catch {
          setCloseNote('This item was already closed. Reopen the email to see it as it is now.');
        }
      } else {
        setCloseNote(
          err instanceof ApiError
            ? `Couldn't update this item (${err.status}). Try again.`
            : "Couldn't reach the server. Try again.",
        );
      }
    } finally {
      setBusy(false);
    }
  }

  async function propose(run: () => Promise<unknown>, itemId: string | null) {
    setBusy(true);
    setNotice(null);
    setCloseNote(null);
    try {
      await run();
      setNotice({ text: 'Waiting for your approval in Approvals. Nothing is created until you approve.', itemId });
      setReply('');
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.detail.startsWith('not_allowed_when_')) {
        // The item was closed (on another device, or just now): nothing was
        // proposed. Show the email as it is now instead of a stale card (#582).
        try {
          setEmail(await call((api) => api.email(id)));
          setCloseNote('This item is closed, so nothing was proposed. Showing it as it is now.');
        } catch {
          setCloseNote('This item is closed, so nothing was proposed. Reopen the email to see it as it is now.');
        }
        return;
      }
      setNotice({ text: errorText(err).replace("Couldn't load", "Couldn't propose"), itemId });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Screen>
      <Stack.Screen
        options={{
          headerShown: true,
          title: 'Email',
          ...back,
          // Follow the theme, like the task and person pages (#377).
          headerStyle: { backgroundColor: t.surface },
          headerTintColor: t.text,
        }}
      />
      <ScrollView contentContainerStyle={styles.content}>
        {error && (
          <Text accessibilityRole="alert" style={{ color: t.danger }}>
            {error}
          </Text>
        )}
        {email && (
          <>
            <Card>
              <CardTitle>{email.subject || '(no subject)'}</CardTitle>
              <CardMeta>
                {email.sender} · {formatDateTime(email.received_at)}
              </CardMeta>
              {email.flags.map((f) => (
                <Text key={f} accessibilityRole="alert" style={{ color: t.danger }}>
                  {FLAG_TEXT[f] ?? f}
                </Text>
              ))}
            </Card>
            {closeNote && (
              <Text accessibilityRole="alert" style={{ color: t.text }}>
                {closeNote}
              </Text>
            )}
            {email.items.map((i) => (
              <Card key={i.id}>
                <CardTitle>{itemLine(i)}</CardTitle>
                <CardMeta>{ITEM_STATUS[i.status] ?? 'Found by the inbox reader'}</CardMeta>
                {i.status === 'open' && (
                  <View style={styles.row}>
                    <Button label="Mark done" disabled={busy} onPress={() => void close(i.id, 'done')} />
                    <Button label="Dismiss" disabled={busy} onPress={() => void close(i.id, 'dismiss')} />
                  </View>
                )}
                {i.status === 'open' && features.calendar && i.kind === 'meeting' && i.at_time && (
                  <Button
                    label="Add to my assistant's calendar"
                    disabled={busy}
                    onPress={() => void propose(() => call((api) => api.proposeEvent(i.id)), i.id)}
                  />
                )}
              </Card>
            ))}
            {features.drafts && (
              <Card>
                <CardTitle>Draft a reply (not sent)</CardTitle>
                <CardMeta>Your own words. It becomes a Gmail draft only after you approve.</CardMeta>
                <TextInput
                  accessibilityLabel="Reply text"
                  multiline
                  value={reply}
                  maxLength={10000}
                  onChangeText={setReply}
                  style={[styles.input, { color: t.text, borderColor: t.border }]}
                />
                <Button
                  label="Propose draft"
                  disabled={busy || !reply.trim()}
                  onPress={() => void propose(() => call((api) => api.replyDraft(email.id, reply)), null)}
                />
              </Card>
            )}
            {notice && (
              <View style={{ gap: 8 }}>
                <Text accessibilityRole="alert" style={{ color: t.text }}>
                  {notice.text}
                </Text>
                <Button label="Open Approvals" onPress={() => router.push(appHref('/approvals') as never)} />
              </View>
            )}
            <Text selectable style={{ color: t.text }}>
              {email.body}
            </Text>
          </>
        )}
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.lg, gap: space.md },
  row: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm },
  input: { borderWidth: 1, borderRadius: radius.sm, padding: 10, minHeight: 100, textAlignVertical: 'top' },
});
