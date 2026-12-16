import { useCallback, useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Commitment, TaskSuggestions } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { actionError, errorText, staleItem } from '@/usePaged';

export const SUGGESTIONS_HELP =
  'Nothing counts until you accept it. Accepted reminders and promises go to ' +
  'Commitments and your daily checklist; dates go on the person’s card.';

export const REVIEW_HINT = 'From your capture. Accept what you want to keep.';

type Kind = 'commitment' | 'fact';

interface Row {
  kind: Kind;
  id: string;
  title: string;
  meta: string;
  status: string;
}

function commitmentMeta(c: Commitment): string {
  const due = c.due ? `, due ${c.due}` : '';
  if (c.direction === 'self') return `Reminder${c.who ? ` about ${c.who}` : ''}${due}`;
  return c.direction === 'by_me' ? `You promised ${c.who}${due}` : `${c.who} promised you${due}`;
}

function rows(s: TaskSuggestions): Row[] {
  const out: Row[] = s.commitments.map((c) => ({
    kind: 'commitment' as const,
    id: c.id,
    title: c.what,
    meta: commitmentMeta(c),
    status: c.status,
  }));
  for (const f of s.facts) {
    const when =
      f.month && f.day ? `, ${String(f.month).padStart(2, '0')}-${String(f.day).padStart(2, '0')}` : '';
    out.push({
      kind: 'fact',
      id: f.id,
      title: f.text,
      meta: `${f.kind === 'date' ? 'Date' : 'Wants'}: ${f.person_name}${when}`,
      status: f.status,
    });
  }
  return out;
}

const DONE: Record<string, string> = {
  open: 'accepted',
  accepted: 'accepted',
  done: 'done',
  dismissed: 'dismissed',
};

/**
 * The records a task suggested (#74), with Accept and Dismiss. The thread's
 * suggestion message is text; this is where you act on it. Reloads when the
 * thread changes (``version``).
 */
export function Suggestions({
  taskId,
  version = 0,
  highlight = false,
}: {
  taskId: string;
  version?: number;
  /** Opened from "Review suggestions" after a capture (#78). */
  highlight?: boolean;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [data, setData] = useState<TaskSuggestions | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      call((api) => api.taskSuggestions(taskId))
        .then((s) => {
          setData(s);
          setError(null);
        })
        .catch((err: unknown) => setError(errorText(err))),
    [call, taskId],
  );

  useEffect(() => {
    void load();
  }, [load, version]);
  useRefreshOnFocus(load);

  async function decide(row: Row, action: 'accept' | 'dismiss') {
    try {
      if (row.kind === 'commitment') {
        await call((api) => api.moveCommitment(row.id, action));
      } else {
        await call((api) => api.moveFact(row.id, action));
      }
      await load();
    } catch (err) {
      setError(actionError(err, 'update'));
      if (staleItem(err)) void load();
    }
  }

  const items = data ? rows(data) : [];
  if (items.length === 0 && !error) return null;
  const waiting = items.filter((r) => r.status === 'suggested').length;

  return (
    <View
      accessibilityLabel="Suggestions"
      style={[
        styles.box,
        { borderColor: t.border },
        highlight && waiting > 0 && [styles.highlight, { borderColor: t.primary }],
      ]}
    >
      <Text style={[styles.heading, { color: t.text }]}>
        Suggestions{waiting ? ` (${waiting} to decide)` : ''}
      </Text>
      {highlight && waiting > 0 && (
        <Text style={{ color: t.text }}>{REVIEW_HINT}</Text>
      )}
      <Text style={{ color: t.muted, fontSize: 13 }}>{SUGGESTIONS_HELP}</Text>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      {items.map((row) => (
        <Card key={`${row.kind}:${row.id}`}>
          <CardTitle>{row.title}</CardTitle>
          <CardMeta>{row.meta}</CardMeta>
          {row.status === 'suggested' ? (
            <View style={styles.row}>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={`Accept: ${row.title}`}
                onPress={() => void decide(row, 'accept')}
              >
                <Text style={{ color: t.primary, fontWeight: '600' }}>Accept</Text>
              </Pressable>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={`Dismiss: ${row.title}`}
                onPress={() => void decide(row, 'dismiss')}
              >
                <Text style={{ color: t.muted, fontWeight: '600' }}>Dismiss</Text>
              </Pressable>
            </View>
          ) : (
            <Badge
              label={DONE[row.status] ?? row.status}
              tone={row.status === 'dismissed' ? 'neutral' : 'ok'}
            />
          )}
        </Card>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6, padding: 12, borderBottomWidth: 1 },
  highlight: { borderWidth: 2, borderRadius: 10, margin: 6 },
  heading: { fontSize: 15, fontWeight: '700' },
  row: { flexDirection: 'row', gap: 16, marginTop: 4 },
});
