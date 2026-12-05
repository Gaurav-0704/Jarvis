import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import type { Task, TaskStatus } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { CaptureBox } from '@/capture/CaptureBox';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { formatDateTime } from '@/format';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

const FILTERS: { label: string; value: TaskStatus | 'all' }[] = [
  { label: 'Open', value: 'open' },
  { label: 'Done', value: 'done' },
  { label: 'All', value: 'all' },
];

/** Tasks tab: one thread per task (#30). */
// The click-through on staging (#74): a capture typed into the plain-task
// field just under the capture box was saved as a task title and filed
// nothing. The two inputs now say what each one does.
export const CAPTURE_HELP =
  'Write it the way you would say it. It’s filed for you: reminders, promises and dates come back as suggestions to accept.';
export const PLAIN_TASK_HELP = 'Just a title for your task list. Nothing is read or filed.';

export default function TasksScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [filter, setFilter] = useState<TaskStatus | 'all'>('open');
  const [title, setTitle] = useState('');
  const [error, setError] = useState<string | null>(null);
  const list = usePaged<Task, string>(filter, async (api, cursor) => {
    const page = await api.tasks({ status: filter === 'all' ? undefined : filter, cursor });
    return { items: page.items, next: page.next_cursor };
  });

  async function create() {
    const clean = title.trim();
    if (!clean) return;
    try {
      const task = await call((api) => api.createTask(clean));
      setTitle('');
      setError(null);
      if (filter !== 'done') list.prepend([task]);
    } catch (err) {
      setError(errorText(err).replace("Couldn't load", "Couldn't create the task"));
    }
  }

  const header = (
    <View style={styles.header}>
      <Text style={[styles.section, { color: t.text }]}>Quick capture</Text>
      <Text style={{ color: t.muted, fontSize: 13 }}>{CAPTURE_HELP}</Text>
      <CaptureBox />
      <Text style={[styles.section, { color: t.text }]}>Plain task</Text>
      <Text style={{ color: t.muted, fontSize: 13 }}>{PLAIN_TASK_HELP}</Text>
      <View style={styles.row}>
        <TextInput
          accessibilityLabel="New task"
          placeholder="Task title (not filed)"
          placeholderTextColor={t.muted}
          value={title}
          maxLength={200}
          onChangeText={setTitle}
          onSubmitEditing={() => void create()}
          style={[styles.input, { color: t.text, borderColor: t.border }]}
        />
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Add task"
          disabled={!title.trim()}
          onPress={() => void create()}
          style={[styles.add, { backgroundColor: t.primary }, !title.trim() && styles.disabled]}
        >
          <Text style={{ color: t.onPrimary, fontWeight: '600' }}>Add</Text>
        </Pressable>
      </View>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      <View style={styles.row} accessibilityRole="tablist">
        {FILTERS.map((f) => (
          <Pressable
            key={f.value}
            accessibilityRole="tab"
            accessibilityState={{ selected: filter === f.value }}
            onPress={() => setFilter(f.value)}
            style={[
              styles.chip,
              { borderColor: filter === f.value ? t.primary : t.border },
            ]}
          >
            <Text style={{ color: filter === f.value ? t.primary : t.muted }}>{f.label}</Text>
          </Pressable>
        ))}
      </View>
    </View>
  );

  return (
    <Screen>
      <PagedList
        list={list}
        header={header}
        keyOf={(task) => task.id}
        emptyTitle={filter === 'done' ? 'No finished tasks' : 'No tasks yet'}
        emptyBody="Add one above. Each task gets its own thread."
        render={(task) => (
          <Card
            accessibilityLabel={`Task: ${task.title}, ${task.status}`}
            onPress={() => router.push({ pathname: '/task/[id]', params: { id: task.id } })}
          >
            <CardTitle>{task.title}</CardTitle>
            <CardMeta>Created {formatDateTime(task.created_at)}</CardMeta>
            <Badge label={task.status} tone={task.status === 'done' ? 'ok' : 'neutral'} />
            {task.ceo === 'business' && <Badge label="Business" />}
          </Card>
        )}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: { gap: 8, marginBottom: 4 },
  section: { fontSize: 15, fontWeight: '700', marginTop: 4 },
  row: { flexDirection: 'row', gap: 8, alignItems: 'center' },
  input: { flex: 1, borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
  add: { borderRadius: 10, paddingHorizontal: 16, paddingVertical: 10 },
  disabled: { opacity: 0.5 },
  chip: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 12, paddingVertical: 4 },
});
