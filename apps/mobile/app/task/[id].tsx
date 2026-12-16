import { Stack, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import { usePageTitle } from '@/pageTitle';
import type { Task } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Thread } from '@/chat/Thread';
import { Screen } from '@/components/Screen';
import { BUSINESS_QUICK } from '@/tasks/business';
import { HeldItems } from '@/tasks/HeldItems';
import { PlanConfirm } from '@/tasks/PlanConfirm';
import { Suggestions } from '@/tasks/Suggestions';
import { WebPages } from '@/tasks/WebPages';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

/** A task's own thread, with a done / reopen toggle (#30). */
export default function TaskScreen() {
  const { id, focus } = useLocalSearchParams<{ id: string; focus?: string }>();
  const t = useTheme();
  const back = useBackFallback('/tasks'); // after a reload, Back opens the tab (#380)
  usePageTitle('Task'); // generic: no personal data in the browser tab (#382)
  const { call } = useAuth();
  const [task, setTask] = useState<Task | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [messages, setMessages] = useState(0);

  useEffect(() => {
    let active = true;
    call((api) => api.task(id))
      .then((loaded) => active && setTask(loaded))
      .catch((err: unknown) => active && setError(errorText(err)));
    return () => {
      active = false;
    };
  }, [call, id]);

  async function toggle() {
    if (!task) return;
    const status = task.status === 'done' ? 'open' : 'done';
    try {
      setTask(await call((api) => api.updateTask(task.id, status)));
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <Screen>
      <Stack.Screen
        options={{
          headerShown: true,
          title: task?.title ?? 'Task',
          ...back,
          headerStyle: { backgroundColor: t.surface },
          headerTintColor: t.text,
        }}
      />
      {error && (
        <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
          {error}
        </Text>
      )}
      {task && (
        <View style={[styles.bar, { borderColor: t.border }]}>
          <Text style={{ color: t.muted }}>
            Status: {task.status}
            {task.ceo === 'business' ? ' · Business CEO' : ''}
          </Text>
          <Pressable accessibilityRole="button" onPress={() => void toggle()}>
            <Text style={{ color: t.primary, fontWeight: '600' }}>
              {task.status === 'done' ? 'Reopen' : 'Mark done'}
            </Text>
          </Pressable>
        </View>
      )}
      <PlanConfirm taskId={id} version={messages} />
      <Suggestions taskId={id} version={messages} highlight={focus === 'suggestions'} />
      <HeldItems taskId={id} />
      {task?.ceo === 'business' && <WebPages taskId={id} />}
      <Thread
        threadKey={`task:${id}`}
        load={(api, cursor) => api.taskMessages(id, cursor)}
        send={(api, body) => api.sendTaskMessage(id, body)}
        emptyTitle="No messages on this task yet"
        onCount={setMessages}
        quick={task?.ceo === 'business' ? BUSINESS_QUICK : []}
        taskThread
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    padding: 12,
    borderBottomWidth: 1,
  },
  error: { padding: 8, textAlign: 'center' },
});
