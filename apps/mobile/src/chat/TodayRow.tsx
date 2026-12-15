/**
 * The owner's Daily thread (checklist, morning brief, nudges, wrap-up),
 * pinned above the chat and the task list (Phase 12 slice 4). The checklist
 * holds the accepted commitments and the bills, meetings, orders and
 * deadlines found in email; before this it lived in a task called "Daily"
 * somewhere in the task list, where the owner never found it.
 *
 * It shows the first line of the newest post (code-written text) and opens
 * the thread. Nothing shows until the first checklist is built.
 */
import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import type { Task } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { ListRow } from '@/components/ListRow';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { radius, space } from '@/themeTokens';

export const TODAY_TITLE = 'Today: checklist and briefs';
const PREVIEW = 120;

/** First non-empty line of a post, shortened. */
export function previewLine(body: string): string {
  const line = body.split('\n').find((l) => l.trim()) ?? '';
  const clean = line.trim();
  return clean.length > PREVIEW ? `${clean.slice(0, PREVIEW - 1)}\u2026` : clean;
}

export function TodayRow() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [daily, setDaily] = useState<{ task: Task; latest: string | null } | null>(null);

  const load = useCallback(
    () =>
      call(async (api) => {
        const task = await api.dailyTask();
        if (!task) return null;
        const page = await api.taskMessages(task.id);
        const newest = page.items.find((m) => m.role !== 'user');
        return { task, latest: newest ? previewLine(newest.body) : null };
      })
        .then(setDaily)
        .catch(() => undefined), // optional: the chat works without it
    [call],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  if (!daily) return null;
  return (
    <View style={[styles.box, { borderColor: t.border }]}>
      <ListRow
        title={TODAY_TITLE}
        subtitle={daily.latest ?? 'Open your checklist'}
        accessibilityHint="Opens the daily checklist, briefs and nudges"
        onPress={() => router.push({ pathname: '/task/[id]', params: { id: daily.task.id } })}
        last
      />
    </View>
  );
}

const styles = StyleSheet.create({
  box: {
    marginHorizontal: space.md,
    marginTop: space.sm,
    borderWidth: 1,
    borderRadius: radius.control,
    overflow: 'hidden',
  },
});
