import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Switch, Text, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { ApiClient, Task } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';
import { errorText } from '@/usePaged';

/** Same limit as the server's message body. */
export const CAPTURE_MAX = 8000;
// The click-through on staging (#74): a capture typed into a plain-task
// field was saved as a task title and filed nothing. One field now (D12),
// filing by default; the "Just a task" switch says what each mode does.
export const CAPTURE_HELP =
  'Write it the way you would say it. It’s filed for you: reminders, promises and dates come back as suggestions to accept.';
export const PLAIN_TASK_HELP = 'Just a title for your task list. Nothing is read or filed.';
export const TASK_TITLE_MAX = 200;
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
export function CaptureBox({ onTask }: { onTask?: (task: Task) => void } = {}) {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filing, setFiling] = useState<Filing | null>(null);
  /** "Just a task": a plain title, nothing read or filed (only where offered). */
  const [plain, setPlain] = useState(false);
  const [focused, setFocused] = useState(false);
  const clean = text.trim();
  const tooLong = plain && clean.length > TASK_TITLE_MAX;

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
    if (!clean || busy || tooLong) return;
    setBusy(true);
    if (plain && onTask) {
      try {
        const task = await call((api) => api.createTask(clean));
        setText('');
        setError(null);
        onTask(task);
      } catch (err) {
        setError(errorText(err).replace("Couldn't load", "Couldn't create the task"));
      } finally {
        setBusy(false);
      }
      return;
    }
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
  const open1 = focused || text.length > 0;
  return (
    <View style={styles.box}>
      <TextInput
        accessibilityLabel={plain ? 'New task' : 'Quick capture'}
        placeholder={plain ? 'Task title (not filed)' : 'Jot something down to file'}
        placeholderTextColor={t.muted}
        value={text}
        // One line until tapped, so the list stays above the fold (D12).
        multiline={!plain}
        maxLength={plain ? TASK_TITLE_MAX : CAPTURE_MAX}
        onChangeText={setText}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        onSubmitEditing={plain ? () => void submit() : undefined}
        style={[
          type.body,
          styles.input,
          { color: t.text, borderColor: t.controlBorder, backgroundColor: t.surface },
          !plain && open1 && styles.open,
        ]}
      />
      <Text style={[type.caption, { color: t.muted }]}>{plain ? PLAIN_TASK_HELP : CAPTURE_HELP}</Text>
      <View style={styles.row}>
        <Button
          label={plain ? 'Add task' : 'Capture'}
          disabled={!clean || busy || tooLong}
          onPress={() => void submit()}
        />
        {onTask ? (
          <View style={styles.switchRow}>
            <Switch
              accessibilityLabel="Just a task"
              accessibilityHint="Saves a plain title. Nothing is read or filed."
              value={plain}
              onValueChange={(v) => {
                setPlain(v);
                setError(null);
              }}
              trackColor={{ true: t.primary, false: t.controlBorder }}
            />
            <Text style={[type.callout, { color: t.text }]}>Just a task</Text>
          </View>
        ) : null}
      </View>
      {filing && shown && (
        <View style={styles.row}>
          <Text style={[type.callout, { color: t.muted }]}>{shown.text}</Text>
          <Pressable
            accessibilityRole="link"
            accessibilityLabel={shown.link}
            onPress={() => open(filing.task, filing.state === 'filed' && filing.waiting > 0)}
            style={styles.link}
          >
            <Text style={[type.label, { color: t.primary }]}>{shown.link}</Text>
          </Pressable>
        </View>
      )}
      {error && (
        <Text accessibilityRole="alert" style={[type.callout, { color: t.danger }]}>
          {error}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: space.sm, marginBottom: space.sm },
  row: { flexDirection: 'row', gap: space.md, alignItems: 'center', flexWrap: 'wrap' },
  switchRow: { flexDirection: 'row', gap: space.sm, alignItems: 'center', minHeight: MIN_TARGET },
  input: {
    borderWidth: 1,
    borderRadius: radius.control,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    minHeight: MIN_TARGET,
    textAlignVertical: 'top',
  },
  open: { minHeight: 88 },
  link: { minHeight: MIN_TARGET, justifyContent: 'center' },
});
