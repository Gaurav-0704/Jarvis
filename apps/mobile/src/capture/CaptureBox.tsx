import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { ApiClient } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { useTheme } from '@/theme';

/** Same limit as the server's message body. */
export const CAPTURE_MAX = 8000;
export const CAPTURED = 'Filing… This takes a few seconds.';
/** How often, and for how long, to check whether filing is done (#78). */
export const FILING_POLL_MS = 3000;
export const FILING_GIVE_UP_MS = 90_000;

export type Filing =
  | { state: 'filing'; task: string }
  | { state: 'filed'; task: string; waiting: number; note: string | null }
  | { state: 'slow'; task: string };

/** What to say, and the link to show, for each filing state. */
export function filingText(f: Filing): { text: string; link: string } {
  switch (f.state) {
    case 'filing':
      return { text: CAPTURED, link: 'Open the task' };
    case 'filed':
      if (f.waiting > 0) return { text: 'Filed.', link: `Review suggestions (${f.waiting})` };
      // A refusal or failure says why, in the server's words (#361).
      if (f.note) return { text: f.note, link: 'See the reply' };
      return { text: 'Filed. Nothing to accept this time.', link: 'See the reply' };
    case 'slow':
      return { text: 'Still filing.', link: 'Open the task to follow it' };
  }
}

/**
 * Whether the capture's task reached a final state (#361), from the turn's
 * own status rather than the order of its messages: null while it is still
 * working; otherwise how many suggestions wait for a decision and, when it
 * stopped or failed, the note that ended it.
 */
export async function filingDone(
  api: ApiClient,
  task: string,
): Promise<{ waiting: number; note: string | null } | null> {
  const turn = await api.taskTurn(task);
  if (turn.state === 'working') return null;
  const s = await api.taskSuggestions(task);
  const waiting = [...s.commitments, ...s.facts].filter((r) => r.status === 'suggested').length;
  if (turn.state === 'done') return { waiting, note: null };
  // With no note (a closed task, say), still never "Nothing to accept".
  const fallback =
    turn.state === 'failed'
      ? 'Filing didn’t finish. Open the task to try again.'
      : 'Filing stopped. Open the task to see where it got to.';
  return { waiting, note: turn.note ?? fallback };
}

/**
 * Quick capture (#54): jot something down and it gets filed. The server
 * opens a task for it and the Personal CEO suggests what to keep; nothing
 * is saved as a commitment or fact until you accept it. After a capture the
 * box follows the filing and links to the task's Suggestions panel (#78).
 */
export function CaptureBox() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filing, setFiling] = useState<Filing | null>(null);
  const clean = text.trim();

  const filingTask = filing?.state === 'filing' ? filing.task : null;
  useEffect(() => {
    if (!filingTask) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Give up on its own clock (#392 review): a request that never answers
    // must not leave "Filing…" up forever.
    const giveUp = setTimeout(() => {
      if (!active) return;
      active = false;
      clearTimeout(timer);
      setFiling({ state: 'slow', task: filingTask });
    }, FILING_GIVE_UP_MS);
    // One check at a time (#392): the next is scheduled only once this one
    // has answered, so slow responses never overlap.
    const tick = () => {
      if (!active) return;
      call((api) => filingDone(api, filingTask))
        .then((done) => {
          if (!active) return;
          if (done !== null) {
            active = false;
            clearTimeout(giveUp);
            setFiling({ state: 'filed', task: filingTask, ...done });
          } else timer = setTimeout(tick, FILING_POLL_MS);
        })
        .catch(() => {
          if (active) timer = setTimeout(tick, FILING_POLL_MS); // try again
        });
    };
    timer = setTimeout(tick, FILING_POLL_MS);
    return () => {
      active = false;
      clearTimeout(timer);
      clearTimeout(giveUp);
    };
  }, [call, filingTask]);

  async function submit() {
    if (!clean || busy) return;
    setBusy(true);
    try {
      const capture = await call((api) => api.capture(clean));
      setText('');
      setError(null);
      setFiling(capture.task_id ? { state: 'filing', task: capture.task_id } : null);
    } catch (err) {
      setFiling(null);
      setError(
        err instanceof ApiError
          ? `Couldn’t capture that (${err.status}). Your text is still here.`
          : 'Couldn’t reach the server. Your text is still here.',
      );
    } finally {
      setBusy(false);
    }
  }

  function open(task: string, suggestions: boolean) {
    router.push({
      pathname: '/task/[id]',
      params: suggestions ? { id: task, focus: 'suggestions' } : { id: task },
    });
  }

  const shown = filing ? filingText(filing) : null;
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
      </View>
      {filing && shown && (
        <View style={styles.row}>
          <Text style={{ color: t.muted }}>{shown.text}</Text>
          <Pressable
            accessibilityRole="link"
            accessibilityLabel={shown.link}
            onPress={() =>
              open(filing.task, filing.state === 'filed' && filing.waiting > 0)
            }
          >
            <Text style={{ color: t.primary, fontWeight: '600' }}>{shown.link}</Text>
          </Pressable>
        </View>
      )}
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 8, marginBottom: 8 },
  row: { flexDirection: 'row', gap: 12, alignItems: 'center', flexWrap: 'wrap' },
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
