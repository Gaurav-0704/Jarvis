import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { useTheme } from '@/theme';

/** Same limit as the server's message body. */
export const CAPTURE_MAX = 8000;
export const CAPTURED = 'Captured. It’s being filed in a new task.';

interface Status {
  ok: boolean;
  text: string;
  task?: string;
}

/**
 * Quick capture (#54): jot something down and it gets filed. The server
 * opens a task for it and the Personal CEO suggests what to keep; nothing
 * is saved as a commitment or fact until you accept it.
 */
export function CaptureBox() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const clean = text.trim();

  async function submit() {
    if (!clean || busy) return;
    setBusy(true);
    try {
      const capture = await call((api) => api.capture(clean));
      setText('');
      setStatus({ ok: true, text: CAPTURED, task: capture.task_id ?? undefined });
    } catch (err) {
      setStatus({
        ok: false,
        text:
          err instanceof ApiError
            ? `Couldn’t capture that (${err.status}). Your text is still here.`
            : 'Couldn’t reach the server. Your text is still here.',
      });
    } finally {
      setBusy(false);
    }
  }

  const task = status?.ok ? status.task : undefined;
  return (
    <View style={styles.box}>
      <TextInput
        accessibilityLabel="Quick capture"
        placeholder="Jot something down to file"
        placeholderTextColor={t.muted}
        value={text}
        multiline
        maxLength={CAPTURE_MAX}
        onChangeText={setText}
        style={[styles.input, { color: t.text, borderColor: t.border }]}
      />
      <View style={styles.row}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Capture"
          disabled={!clean || busy}
          onPress={() => void submit()}
          style={[
            styles.button,
            { backgroundColor: t.primary },
            (!clean || busy) && styles.disabled,
          ]}
        >
          <Text style={{ color: t.onPrimary, fontWeight: '600' }}>Capture</Text>
        </Pressable>
        {task && (
          <Pressable
            accessibilityRole="link"
            accessibilityLabel="Open the capture's task"
            onPress={() => router.push({ pathname: '/task/[id]', params: { id: task } })}
          >
            <Text style={{ color: t.primary }}>Open task</Text>
          </Pressable>
        )}
      </View>
      {status && (
        <Text
          accessibilityRole={status.ok ? 'text' : 'alert'}
          style={{ color: status.ok ? t.muted : t.danger }}
        >
          {status.text}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 8, marginBottom: 8 },
  row: { flexDirection: 'row', gap: 12, alignItems: 'center' },
  input: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
    minHeight: 64,
    textAlignVertical: 'top',
  },
  button: { borderRadius: 10, paddingHorizontal: 16, paddingVertical: 10 },
  disabled: { opacity: 0.5 },
});
