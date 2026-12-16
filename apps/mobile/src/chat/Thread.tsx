/**
 * A message thread with a composer. Used for the main chat and for task
 * threads. Newest messages sit at the bottom (inverted list); scrolling up
 * loads older pages.
 *
 * Phase 12 slice 4: the main chat is where the owner talks to the
 * assistant, so it
 * - shows "thinking" at once while a message is being sent (the first reply
 *   takes a few seconds);
 * - shows each task a message started right in the chat (`TaskCard`): the
 *   plan, live progress, then the answer with its verification and sources,
 *   or a next step when there is no usable answer;
 * - lets the owner add detail to such a task from the same composer.
 */
import { useRouter } from 'expo-router';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { ComponentRef, ReactNode } from 'react';
import {
  AccessibilityInfo,
  ActivityIndicator,
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import type { TextInputKeyPressEvent } from 'react-native';

import type { ApiClient, Message, Page, Posted } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { NOTHING_MORE, splitBudget } from '@/chat/budgetLine';
import { stripUnverified } from '@/chat/taskProgress';
import { Orb } from '@/chat/Orb';
import { TaskCard } from '@/chat/TaskCard';
import { VerificationBadge } from '@/chat/VerificationBadge';
import { EmptyState } from '@/components/EmptyState';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useAssistantName } from '@/useAssistantName';
import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';
import { errorText, usePaged } from '@/usePaged';

export const MAX_MESSAGE_LENGTH = 8000;
/** How often an open thread checks for new messages (#76). */
export const THREAD_POLL_MS = 10_000;
/** How many of the newest task cards keep following their task live. */
export const LIVE_TASKS = 3;

export interface ThreadProps {
  /** Stable key for the thread (reloads when it changes). */
  threadKey: string;
  load(api: ApiClient, cursor: string | null): Promise<Page<Message>>;
  send(api: ApiClient, body: string): Promise<Posted>;
  emptyTitle: string;
  emptyBody?: string;
  /** Called with the number of loaded messages whenever it changes. */
  onCount?(count: number): void;
  /** Fixed messages the owner can send with one tap, above the composer
   * (for example "Ask the board", #141). Sent exactly like typed text. */
  quick?: readonly { label: string; body: string }[];
  /** Main chat: show each task a message started, with its answer, in the
   * thread (Phase 12 slice 4). */
  followTasks?: boolean;
  /** Shown above the thread, always in view (the main chat's Today card). */
  header?: ReactNode;
  /** A task's own thread: every unchecked CEO reply says "Not checked", as
   * the task card does; the main chat marks only replies code marked. */
  taskThread?: boolean;
}

export function Thread({
  threadKey,
  load,
  send,
  emptyTitle,
  emptyBody,
  onCount,
  quick = [],
  followTasks = false,
  header,
  taskThread = false,
}: ThreadProps) {
  const t = useTheme();
  const { call } = useAuth();
  const assistantName = useAssistantName();
  const list = usePaged<Message, string>(
    threadKey,
    async (api, cursor) => {
      const page = await load(api, cursor);
      return { items: page.items, next: page.next_cursor };
    },
    (m) => m.id,
  );
  // Agent results arrive in the background: check for new messages while the
  // thread is open, and when it's opened again or the app comes back.
  useRefreshOnFocus(list.refreshTop, { everyMs: THREAD_POLL_MS });
  // The web build doesn't use `inverted`: react-native-web 0.21 flipped the
  // list three times, showing the thread upside down (#81). It lists the
  // messages oldest first, keeps to the newest one at the bottom, and loads
  // earlier ones from a link at the top. Native keeps the inverted list.
  const web = Platform.OS === 'web';
  const data = web ? [...list.items].reverse() : list.items;
  const listRef = useRef<FlatList<Message>>(null);
  const atBottom = useRef(true);
  const count = list.items.length;
  // New replies are announced (rule: screen readers hear what arrives). Web
  // reads the live region below; native announces it.
  const newest = list.items[0];
  const heard =
    newest && newest.role !== 'user'
      ? `${newest.role === 'system' ? 'Note' : assistantName}: ${readBubble(newest, taskThread).text}`
      : '';
  useEffect(() => {
    if (heard && Platform.OS !== 'web') AccessibilityInfo.announceForAccessibility(heard);
  }, [heard]);
  useEffect(() => {
    onCount?.(count);
  }, [count, onCount]);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  /** "Add detail": the next message goes to this task's thread. */
  const [target, setTarget] = useState<string | null>(null);
  /** Bumped when the owner posts to a task, so its card follows it again. */
  const [kicks, setKicks] = useState<Record<string, number>>({});
  const input = useRef<ComponentRef<typeof TextInput>>(null);

  // Each started task is shown under the reply to the message that started
  // it (the message just after it), or under the message itself when the
  // reply hasn't loaded. The newest few follow their task live.
  const cards = useMemo(() => {
    const under = new Map<string, string>();
    const live = new Set<string>();
    const shown = new Set<string>();
    if (!followTasks) return { under, live, shown };
    const oldestFirst = [...list.items].reverse();
    oldestFirst.forEach((m, i) => {
      if (m.role !== 'user' || !m.started_task) return;
      const next = oldestFirst[i + 1];
      under.set(next && next.role !== 'user' ? next.id : m.id, m.started_task);
      shown.add(m.id);
    });
    for (const id of [...under.values()].slice(-LIVE_TASKS)) live.add(id);
    return { under, live, shown };
  }, [followTasks, list.items]);

  const text = draft.trim();
  const canSend = !sending && text.length > 0 && text.length <= MAX_MESSAGE_LENGTH;

  async function submit() {
    if (!canSend) return;
    await post(text, true);
  }

  async function post(body: string, typed: boolean) {
    if (sending) return;
    const task = typed ? target : null;
    setSending(body);
    setSendError(null);
    if (typed) setDraft('');
    try {
      if (task) {
        // Adds to the task's own thread; its card here follows the new turn.
        await call((api) => api.sendTaskMessage(task, body));
        setKicks((k) => ({ ...k, [task]: (k[task] ?? 0) + 1 }));
        setTarget(null);
      } else {
        const posted = await call((api) => send(api, body));
        // The list is newest first; the response is oldest first.
        atBottom.current = true; // show what was just sent
        list.prepend([...posted.messages].reverse());
      }
    } catch (err) {
      if (typed) setDraft(body); // the text is never lost
      setSendError(errorText(err).replace("Couldn't load", "Couldn't send"));
    } finally {
      setSending(null);
    }
  }

  function addDetail(taskId: string) {
    setTarget(taskId);
    input.current?.focus();
  }

  function onKeyPress(e: TextInputKeyPressEvent) {
    // Web: Enter sends, Shift+Enter adds a line.
    const shift = (e.nativeEvent as { shiftKey?: boolean }).shiftKey;
    if (Platform.OS === 'web' && e.nativeEvent.key === 'Enter' && !shift) {
      e.preventDefault();
      void submit();
    }
  }

  const pending = sending ? (
    <View style={styles.pending} accessibilityLiveRegion="polite" aria-live="polite">
      <View style={[styles.item, styles.mine]}>
        <View style={[styles.bubble, { backgroundColor: t.primary }, styles.faded]}>
          <Text style={[type.body, { color: t.onPrimary }]}>{sending}</Text>
        </View>
      </View>
      <View style={styles.thinking}>
        <Orb working size={20} />
        <Text style={[type.callout, { color: t.muted }]}>{`${assistantName} is thinking…`}</Text>
      </View>
    </View>
  ) : null;

  return (
    <KeyboardAvoidingView style={styles.flex} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      {header}
      <Text style={styles.hidden} accessibilityLiveRegion="polite" aria-live="polite">
        {heard}
      </Text>
      {list.loading ? (
        <ActivityIndicator style={styles.flex} accessibilityLabel="Loading messages" />
      ) : list.items.length === 0 && !list.error && !sending ? (
        <EmptyState title={emptyTitle} body={emptyBody} />
      ) : (
        <FlatList
          ref={listRef}
          inverted={!web}
          data={data}
          keyExtractor={(m) => m.id}
          // Native (inverted): the end is the top, where older messages load.
          onEndReached={web ? undefined : () => void list.loadMore()}
          onEndReachedThreshold={0.3}
          scrollEventThrottle={32}
          onScroll={(e) => {
            if (!web) return;
            const { contentOffset, contentSize, layoutMeasurement } = e.nativeEvent;
            atBottom.current = contentSize.height - contentOffset.y - layoutMeasurement.height < 80;
          }}
          onContentSizeChange={() => {
            if (web && atBottom.current) listRef.current?.scrollToEnd({ animated: false });
          }}
          ListHeaderComponent={
            web ? (
              list.hasMore ? (
                <Pressable
                  accessibilityRole="button"
                  accessibilityLabel="Load earlier messages"
                  onPress={() => {
                    atBottom.current = false;
                    void list.loadMore();
                  }}
                  style={styles.earlier}
                >
                  <Text style={[type.label, { color: t.primary }]}>Load earlier messages</Text>
                </Pressable>
              ) : undefined
            ) : (
              // Inverted: the header sits at the bottom, by the composer.
              (pending ?? undefined)
            )
          }
          refreshControl={
            // Native only; on the web the thread updates on its own (above).
            <RefreshControl refreshing={list.refreshing} onRefresh={() => void list.refreshTop()} />
          }
          // Web: a short thread sits at the bottom, by the composer.
          contentContainerStyle={[styles.list, web && styles.bottom]}
          renderItem={({ item }) => {
            const task = cards.under.get(item.id);
            return (
              <View style={styles.entry}>
                <Bubble message={item} showTaskLink={!cards.shown.has(item.id)} taskThread={taskThread} />
                {task ? (
                  <View style={styles.card}>
                    <TaskCard
                      taskId={task}
                      live={cards.live.has(task)}
                      kick={kicks[task] ?? 0}
                      onAddDetail={addDetail}
                    />
                  </View>
                ) : null}
              </View>
            );
          }}
          ListFooterComponent={
            <>
              {web ? pending : null}
              {list.error ? (
                <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
                  {list.error}
                </Text>
              ) : null}
            </>
          }
        />
      )}
      {sendError && (
        <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
          {sendError}
        </Text>
      )}
      {quick.length > 0 && (
        <View style={[styles.quick, { borderColor: t.border }]}>
          {quick.map((q) => (
            <Pressable
              key={q.label}
              accessibilityRole="button"
              accessibilityLabel={q.label}
              disabled={!!sending}
              onPress={() => void post(q.body, false)}
              style={[styles.chip, { borderColor: t.primary }, sending && styles.disabled]}
            >
              <Text style={[type.label, { color: t.primary }]}>{q.label}</Text>
            </Pressable>
          ))}
        </View>
      )}
      {target && (
        <View style={[styles.target, { backgroundColor: t.primarySoft }]}>
          <Text style={[type.caption, { color: t.text, flex: 1 }]}>
            Adding detail to this task. It picks up from where it stopped.
          </Text>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Cancel adding detail"
            onPress={() => setTarget(null)}
            style={styles.cancel}
          >
            <Text style={[type.label, { color: t.primary }]}>Cancel</Text>
          </Pressable>
        </View>
      )}
      <View style={[styles.composer, { borderColor: t.border, backgroundColor: t.surface }]}>
        <TextInput
          ref={input}
          accessibilityLabel="Message"
          placeholder={target ? 'Add detail' : 'Message'}
          placeholderTextColor={t.muted}
          multiline
          maxLength={MAX_MESSAGE_LENGTH}
          value={draft}
          onChangeText={setDraft}
          onKeyPress={onKeyPress}
          style={[
            type.body,
            styles.input,
            {
              color: t.text,
              borderColor: t.controlBorder,
              backgroundColor: t.background,
            },
          ]}
        />
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Send"
          disabled={!canSend}
          onPress={() => void submit()}
          style={[styles.send, { backgroundColor: t.primary }, !canSend && styles.disabled]}
        >
          <Text style={[type.label, { color: t.onPrimary }]}>{sending ? '…' : 'Send'}</Text>
        </Pressable>
      </View>
    </KeyboardAvoidingView>
  );
}

export { BUDGET_PREFIX, splitBudget } from './budgetLine';

/**
 * A message's text, its budget line and whether it shows the "Not checked"
 * chip (#621). The budget line comes off first, then code's not-verified
 * marker, as on the task card. A checked message is never split.
 *
 * The chip follows the task card: a plan hand-off (a budget line for a
 * department, "Model budget: up to $X …") is the plan, not an answer, so
 * it has none. In a task's thread every other unchecked assistant reply
 * has one; in the main chat only a reply code marked (the marker or a
 * budget line), so router acknowledgements stay plain (#655 review).
 */
export function readBubble(
  message: Message,
  taskThread = false,
): { text: string; budget: string | null; unchecked: boolean } {
  if (message.role !== 'assistant' || message.verification) {
    return { text: message.body, budget: null, unchecked: false };
  }
  const split = splitBudget(message.body);
  const { body, unverified } = stripUnverified(split.text);
  const plan = split.budget !== null && !split.budget.startsWith(NOTHING_MORE);
  const marked = unverified || split.budget !== null;
  return { text: body, budget: split.budget, unchecked: !plan && (taskThread || marked) };
}

function Bubble({
  message,
  showTaskLink,
  taskThread,
}: {
  message: Message;
  showTaskLink: boolean;
  taskThread: boolean;
}) {
  const t = useTheme();
  const router = useRouter();
  const mine = message.role === 'user';
  const system = message.role === 'system';
  const who = mine ? 'You' : system ? 'System' : 'Assistant';
  const { text, budget, unchecked } = readBubble(message, taskThread);
  return (
    <View style={[styles.item, mine ? styles.mine : styles.theirs]}>
      <View style={styles.row}>
        {!mine && !system ? <Orb size={20} /> : null}
        <View
          style={[
            styles.bubble,
            mine
              ? { backgroundColor: t.primary }
              : system
                ? {
                    backgroundColor: t.surfaceRaised,
                    borderColor: t.border,
                    borderWidth: 1,
                  }
                : {
                    backgroundColor: t.surface,
                    borderColor: t.border,
                    borderWidth: 1,
                  },
          ]}
          accessibilityLabel={`${who}: ${text}`}
        >
          <Text
            style={[
              system ? type.callout : type.body,
              { color: mine ? t.onPrimary : system ? t.muted : t.text },
            ]}
            selectable
          >
            {text}
          </Text>
        </View>
      </View>
      {budget && <Text style={[type.caption, styles.budget, { color: t.muted }]}>{budget}</Text>}
      {message.verification ? (
        <VerificationBadge verification={message.verification} />
      ) : unchecked ? (
        <VerificationBadge verification={null} />
      ) : null}
      {message.started_task && (
        <Pressable
          accessibilityRole="link"
          accessibilityLabel="Open the task this started"
          onPress={() =>
            router.push({
              pathname: '/task/[id]',
              params: { id: message.started_task as string },
            })
          }
          style={styles.link}
        >
          <Text style={[type.caption, { color: t.primary, fontWeight: '600' }]}>
            {showTaskLink ? 'Started a task. Open it' : 'Open the task'}
          </Text>
        </Pressable>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  earlier: {
    alignSelf: 'center',
    minHeight: MIN_TARGET,
    justifyContent: 'center',
    padding: space.sm,
  },
  flex: { flex: 1 },
  list: { padding: space.md, gap: space.md },
  bottom: { flexGrow: 1, justifyContent: 'flex-end' },
  entry: { gap: space.xs },
  item: { maxWidth: '88%', gap: space.xs },
  mine: { alignSelf: 'flex-end', alignItems: 'flex-end' },
  theirs: { alignSelf: 'flex-start' },
  row: { flexDirection: 'row', alignItems: 'flex-end', gap: space.sm },
  bubble: {
    borderRadius: radius.card - 4,
    paddingVertical: space.sm + 2,
    paddingHorizontal: space.lg,
    flexShrink: 1,
  },
  faded: { opacity: 0.7 },
  card: { maxWidth: 640, width: '100%', alignSelf: 'flex-start' },
  pending: { gap: space.sm, paddingTop: space.sm },
  thinking: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  link: { minHeight: MIN_TARGET, justifyContent: 'center' },
  budget: { paddingLeft: 20 + space.sm },
  composer: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: space.sm,
    padding: space.sm,
    borderTopWidth: 1,
  },
  input: {
    flex: 1,
    minHeight: MIN_TARGET,
    maxHeight: 140,
    borderWidth: 1,
    borderRadius: radius.control,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
  },
  send: {
    minHeight: MIN_TARGET,
    minWidth: MIN_TARGET,
    justifyContent: 'center',
    alignItems: 'center',
    borderRadius: radius.control,
    paddingHorizontal: space.lg,
  },
  disabled: { opacity: 0.5 },
  // Read by screen readers only.
  hidden: { position: 'absolute', width: 1, height: 1, overflow: 'hidden', opacity: 0 },
  error: { padding: space.sm, textAlign: 'center' },
  quick: {
    flexDirection: 'row',
    gap: space.sm,
    paddingHorizontal: space.sm,
    paddingTop: space.sm,
    borderTopWidth: 1,
  },
  chip: {
    minHeight: MIN_TARGET,
    justifyContent: 'center',
    borderWidth: 1,
    borderRadius: radius.pill,
    paddingHorizontal: space.md,
  },
  target: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    paddingHorizontal: space.md,
  },
  cancel: {
    minHeight: MIN_TARGET,
    justifyContent: 'center',
    paddingHorizontal: space.sm,
  },
});
