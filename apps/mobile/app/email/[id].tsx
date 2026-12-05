/**
 * One synced email, as the owner would see it (ADR 0014): the visible text
 * the converter kept, plain text only. Links are not clickable and no image
 * is loaded. Flags say what was removed.
 */
import { Stack, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text } from 'react-native';

import type { EmailView } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { formatDateTime } from '@/format';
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
  const { call } = useAuth();
  const [email, setEmail] = useState<EmailView | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    call((api) => api.email(id))
      .then((e) => active && setEmail(e))
      .catch((err: unknown) => active && setError(errorText(err)));
    return () => {
      active = false;
    };
  }, [call, id]);

  return (
    <Screen>
      <Stack.Screen options={{ headerShown: true, title: 'Email' }} />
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
              </Card>
            ))}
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
});
