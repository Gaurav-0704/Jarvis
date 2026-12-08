/**
 * One synced email, as the owner would see it (ADR 0014): the visible text
 * the converter kept, plain text only. Links are not clickable and no image
 * is loaded. Flags say what was removed.
 */
import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import type { EmailView } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { formatDateTime } from '@/format';
import { onEmailChecked } from '@/google/emailCheck';
import { appHref } from '@/navigation';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

const FLAG_TEXT: Record<string, string> = {
  hidden_text: 'Hidden text was removed.',
  suspect: 'Text with unclear styling was removed.',
  plain_mismatch: 'The plain-text version said more than what is shown.',
  external_styles: 'It links a stylesheet that wasn’t loaded; it may look different in Gmail.',
  suspicious_links: 'Some links look deceptive. Links are never opened from here.',
};

export function itemLine(item: EmailView['items'][number]): string {
  const money = item.amount ? ` ${item.currency} ${item.amount}` : '';
  const when = item.on_date ?? '';
  switch (item.kind) {
    case 'bill':
      return `Bill${money}, due ${when}`;
    case 'meeting':
      return `Meeting on ${when}${item.at_time ? ` at ${item.at_time}` : ''}`;
    case 'order':
      return `Order${money}${when ? `, arriving ${when}` : ''}`;
    default:
      return `Deadline ${when}`;
  }
}

export default function EmailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const t = useTheme();
  const back = useBackFallback('/'); // after a reload, Back opens the thread (#380)
  const { call } = useAuth();
  const router = useRouter();
  const [email, setEmail] = useState<EmailView | null>(null);
  const [features, setFeatures] = useState({ drafts: false, calendar: false });
  const [error, setError] = useState<string | null>(null);
  const [reply, setReply] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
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

  async function propose(run: () => Promise<unknown>) {
    setBusy(true);
    setNotice(null);
    try {
      await run();
      setNotice('Waiting for your approval in Approvals. Nothing is created until you approve.');
      setReply('');
    } catch (err) {
      setNotice(errorText(err).replace("Couldn't load", "Couldn't propose"));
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
            {email.items.map((i) => (
              <Card key={i.id}>
                <CardTitle>{itemLine(i)}</CardTitle>
                <CardMeta>Found by the inbox reader</CardMeta>
                {features.calendar && i.kind === 'meeting' && i.at_time && (
                  <Button
                    label="Add to my assistant's calendar"
                    disabled={busy}
                    onPress={() => void propose(() => call((api) => api.proposeEvent(i.id)))}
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
                  onPress={() => void propose(() => call((api) => api.replyDraft(email.id, reply)))}
                />
              </Card>
            )}
            {notice && (
              <View style={{ gap: 8 }}>
                <Text accessibilityRole="alert" style={{ color: t.text }}>
                  {notice}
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
  content: { padding: 16, gap: 12 },
  input: { borderWidth: 1, borderRadius: 10, padding: 10, minHeight: 100, textAlignVertical: 'top' },
});
