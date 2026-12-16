/**
 * The Inbox (#391): recent synced emails, newest first. Email text is
 * untrusted display data: the subject is shown as plain text, nothing is a
 * link and no HTML is rendered. Only the sender's domain is shown; tapping a
 * row opens the email screen (with Draft a reply).
 */
import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { StyleSheet, Text } from 'react-native';

import type { InboxEmail } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { useEmptyActions } from '@/components/emptyActions';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { closedLabel, itemLine } from '@/emailItems';
import { isActive } from '@/google/access';
import { formatDateTime } from '@/format';
import { useTheme } from '@/theme';
import { usePaged } from '@/usePaged';

type Status = { label: string; tone: 'neutral' | 'ok' | 'warn' };

/** What the reader has done with an email. */
export const READ_LABEL: Record<string, Status> = {
  read: { label: 'Read', tone: 'ok' },
  skipped: { label: 'Skipped (Promotions or Social)', tone: 'neutral' },
  pending: { label: 'Waiting to be read', tone: 'neutral' },
  failed: { label: 'Couldn’t be read', tone: 'warn' },
};

/** A skip because the category lookup gave up: a real email must not look
 * filtered on purpose (#435 review). */
export const NOT_SORTED: Status = { label: 'Not sorted — open to check', tone: 'warn' };

/** The status badge for an email. */
export function readLabel(email: Pick<InboxEmail, 'read_status' | 'skip_reason'>): Status {
  if (email.read_status === 'skipped' && email.skip_reason === 'lookup_failed') return NOT_SORTED;
  return READ_LABEL[email.read_status] ?? { label: email.read_status, tone: 'neutral' };
}

/** A subject line with no text gets a placeholder, never an empty row. */
export function subjectText(subject: string): string {
  return subject.trim() || '(no subject)';
}

export default function InboxScreen() {
  const router = useRouter();
  const { call } = useAuth();
  const { openConnections } = useEmptyActions();
  // Offer Connections only when Gmail isn't working (#645 review): with it
  // connected, an empty Inbox just waits for the next check.
  const [connected, setConnected] = useState<boolean | null>(null);
  useEffect(() => {
    let live = true;
    call((api) => api.googleStatus())
      .then((s) => live && setConnected(isActive(s)))
      // Status unknown: offer Connections, the way to check it.
      .catch(() => live && setConnected(false));
    return () => {
      live = false;
    };
  }, [call]);
  const list = usePaged<InboxEmail, string>(
    'emails',
    async (api, cursor) => {
      const page = await api.emails(cursor);
      return { items: page.items, next: page.next_cursor };
    },
    (e) => e.id,
  );
  return (
    <Screen>
      <PagedList
        riseIn
        list={list}
        keyOf={(e) => e.id}
        emptyTitle="No emails yet"
        emptyBody={
          connected
            ? 'Recent emails show up here after the next check.'
            : 'Connect Gmail in Settings › Connections. Recent emails show up here after the next check.'
        }
        emptyAction={connected === false ? openConnections : undefined}
        render={(e) => (
          <EmailRow email={e} onOpen={() => router.push({ pathname: '/email/[id]', params: { id: e.id } })} />
        )}
      />
    </Screen>
  );
}

function EmailRow({ email, onOpen }: { email: InboxEmail; onOpen(): void }) {
  const t = useTheme();
  const subject = subjectText(email.subject);
  const status = readLabel(email);
  return (
    <Card accessibilityLabel={`Email from ${email.sender_domain}: ${subject}`} onPress={onOpen}>
      <CardTitle>{subject}</CardTitle>
      <CardMeta>
        {email.sender_domain} · {formatDateTime(email.received_at)}
      </CardMeta>
      {email.items.map((i) => {
        // A closed item stays listed, marked and muted, so it never reads as open (#160).
        const closed = closedLabel(i);
        return (
          <Text key={i.id} style={[styles.item, { color: closed ? t.muted : t.text }]}>
            {closed ? `${itemLine(i)} (${closed.toLowerCase()})` : itemLine(i)}
          </Text>
        );
      })}
      <Badge label={status.label} tone={status.tone} />
    </Card>
  );
}

const styles = StyleSheet.create({
  item: { marginTop: 2 },
});
