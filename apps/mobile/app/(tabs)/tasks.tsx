import { useLocalSearchParams, useRouter } from 'expo-router';
import { useState } from 'react';
import { StyleSheet, View } from 'react-native';

import type { CommitmentStatus, Task, TaskStatus } from '@/api/client';
import { CaptureBox } from '@/capture/CaptureBox';
import { TodayRow } from '@/chat/TodayRow';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { SegmentTabs } from '@/components/SegmentTabs';
import { Screen } from '@/components/Screen';
import { formatDateTime } from '@/format';
import { space } from '@/themeTokens';
import { usePaged } from '@/usePaged';

import CommitmentsScreen from './commitments';

export { CAPTURE_HELP, PLAIN_TASK_HELP } from '@/capture/CaptureBox';

type Show = TaskStatus | 'all' | 'commitments';

/** The Commitments filter a link asks for (`?status=open`), if a known one. */
function commitmentFilter(status: string | undefined): CommitmentStatus | undefined {
  return status === 'suggested' || status === 'open' || status === 'done' || status === 'dismissed'
    ? status
    : undefined;
}

const FILTERS: { label: string; value: Show }[] = [
  { label: 'Open', value: 'open' },
  { label: 'Done', value: 'done' },
  { label: 'All', value: 'all' },
  { label: 'Commitments', value: 'commitments' },
];

/**
 * Tasks tab: one thread per task (#30). Phase 12 slice 4:
 * - one capture field (D12): filed by default, "Just a task" for a plain title;
 * - the daily checklist and briefs pinned at the top;
 * - Commitments as a segment here (no longer in the phone bar, slice 2);
 *   `?show=commitments` opens it (links, Today).
 */
export default function TasksScreen() {
  const router = useRouter();
  const {
    show,
    status: linkStatus,
    at,
  } = useLocalSearchParams<{ show?: string; status?: string; at?: string }>();
  const [filter, setFilter] = useState<Show>(show === 'commitments' ? 'commitments' : 'open');
  // Every link is a new navigation (`at` changes, #633 review): follow it
  // each time, even when the owner switched segments since the last one.
  const [linked, setLinked] = useState(at);
  if (at !== linked) {
    setLinked(at);
    if (show === 'commitments') setFilter('commitments');
  }
  const status = filter === 'commitments' ? 'open' : filter;
  const list = usePaged<Task, string>(status, async (api, cursor) => {
    const page = await api.tasks({ status: status === 'all' ? undefined : status, cursor });
    return { items: page.items, next: page.next_cursor };
  });

  const tabs = <SegmentTabs label="Show tasks" options={FILTERS} value={filter} onChange={setFilter} />;

  if (filter === 'commitments') {
    return (
      <Screen>
        <View style={styles.top}>{tabs}</View>
        {/* A new link remounts it on the filter the link asks for. */}
        <CommitmentsScreen key={linked ?? 'tab'} initialFilter={commitmentFilter(linkStatus)} />
      </Screen>
    );
  }

  const header = (
    <View style={styles.header}>
      <CaptureBox onTask={(task) => filter !== 'done' && list.prepend([task])} />
      {tabs}
    </View>
  );

  return (
    <Screen>
      <TodayRow />
      <PagedList
        riseIn
        list={list}
        header={header}
        keyOf={(task) => task.id}
        emptyTitle={filter === 'done' ? 'No finished tasks' : 'No tasks yet'}
        emptyBody="Capture one above, or ask in Chat: each task gets its own thread, and its result shows in Chat too."
        render={(task) => (
          <Card
            accessibilityLabel={`Task: ${task.title}, ${task.status}`}
            onPress={() => router.push({ pathname: '/task/[id]', params: { id: task.id } })}
          >
            <CardTitle>{task.title}</CardTitle>
            <CardMeta>Created {formatDateTime(task.created_at)}</CardMeta>
            <View style={styles.badges}>
              <Badge label={task.status} tone={task.status === 'done' ? 'ok' : 'neutral'} />
              {task.ceo === 'business' && <Badge label="Business" tone="accent" />}
            </View>
          </Card>
        )}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: { gap: space.sm, marginBottom: space.xs },
  top: { paddingHorizontal: space.md, paddingTop: space.sm },
  badges: { flexDirection: 'row', gap: space.sm, flexWrap: 'wrap' },
});
