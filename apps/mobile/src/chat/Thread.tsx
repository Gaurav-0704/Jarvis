/**
 * A message thread with a composer. Used for the main chat and for task
 * threads. Newest messages sit at the bottom (inverted list); scrolling up
 * loads older pages.
 */
import { useRouter } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import {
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
import { VerificationBadge } from '@/chat/VerificationBadge';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { EmptyState } from '@/components/EmptyState';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

export const MAX_MESSAGE_LENGTH = 8000;
/** How often an open thread checks for new messages (#76). */
export const THREAD_POLL_MS = 10_000;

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
}

export function Thread({
  threadKey,
  load,
  send,
  emptyTitle,
  emptyBody,
  onCount,
  quick = [],
}: ThreadProps) {
  const t = useTheme();
  const { call } = useAuth();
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
  useEffect(() => {
    onCount?.(count);
  }, [count, onCount]);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);

  const text = draft.trim();
  const canSend = !sending && text.length > 0 && text.length <= MAX_MESSAGE_LENGTH;

  async function submit() {
    if (!canSend) return;
    await post(text, true);
  }

  async function post(body: string, typed: boolean) {
    if (sending) return;
    setSending(true);
    setSendError(null);
    try {
      const posted = await call((api) => send(api, body));
      // The list is newest first; the response is oldest first.
      atBottom.current = true; // show what was just sent
      list.prepend([...posted.messages].reverse());
      if (typed) setDraft('');
    } catch (err) {
      setSendError(errorText(err).replace("Couldn't load", "Couldn't send"));
    } finally {
      setSending(false);
    }
  }

  function onKeyPress(e: TextInputKeyPressEvent) {
    // Web: Enter sends, Shift+Enter adds a line.
    const shift = (e.nativeEvent as { shiftKey?: boolean }).shiftKey;
    if (Platform.OS === 'web' && e.nativeEvent.key === 'Enter' && !shift) {
      e.preventDefault();
      void submit();
    }
  }

  return (
    <KeyboardAvoidingView
      style={styles.flex}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      {list.loading ? (
        <ActivityIndicator style={styles.flex} accessibilityLabel="Loading messages" />
      ) : list.items.length === 0 && !list.error ? (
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
            atBottom.current =
              contentSize.height - contentOffset.y - layoutMeasurement.height < 80;
          }}
          onContentSizeChange={() => {
            if (web && atBottom.current) listRef.current?.scrollToEnd({ animated: false });
          }}
          ListHeaderComponent={
            web && list.hasMore ? (
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Load earlier messages"
                onPress={() => {
                  atBottom.current = false;
                  void list.loadMore();
                }}
                style={styles.earlier}
              >
                <Text style={{ color: t.primary }}>Load earlier messages</Text>
              </Pressable>
            ) : undefined
          }
          refreshControl={
            // Native only; on the web the thread updates on its own (above).
            <RefreshControl refreshing={list.refreshing} onRefresh={() => void list.refreshTop()} />
          }
          // Web: a short thread sits at the bottom, by the composer.
          contentContainerStyle={[styles.list, web && styles.bottom]}
          renderItem={({ item }) => <Bubble message={item} />}
          ListFooterComponent={
            list.error ? (
              <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
                {list.error}
              </Text>
            ) : undefined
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
              disabled={sending}
              onPress={() => void post(q.body, false)}
              style={[styles.chip, { borderColor: t.primary }, sending && styles.disabled]}
            >
              <Text style={{ color: t.primary, fontWeight: '600' }}>{q.label}</Text>
            </Pressable>
          ))}
        </View>
      )}
      <View style={[styles.composer, { borderColor: t.border, backgroundColor: t.surface }]}>
        <TextInput
          accessibilityLabel="Message"
          placeholder="Message"
          placeholderTextColor={t.muted}
          multiline
          maxLength={MAX_MESSAGE_LENGTH}
          value={draft}
          onChangeText={setDraft}
          onKeyPress={onKeyPress}
          style={[styles.input, { color: t.text, borderColor: t.border }]}
        />
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Send"
          disabled={!canSend}
          onPress={() => void submit()}
          style={[styles.send, { backgroundColor: t.primary }, !canSend && styles.disabled]}
        >
          <Text style={{ color: t.onPrimary, fontWeight: '600' }}>{sending ? '…' : 'Send'}</Text>
        </Pressable>
      </View>
    </KeyboardAvoidingView>
  );
}

function Bubble({ message }: { message: Message }) {
  const t = useTheme();
  const router = useRouter();
  const mine = message.role === 'user';
  const who = mine ? 'You' : message.role === 'system' ? 'System' : 'Assistant';
  return (
    <View style={[styles.item, { alignSelf: mine ? 'flex-end' : 'flex-start' }]}>
      <View
        style={[
          styles.bubble,
          mine
            ? { backgroundColor: t.primary }
            : { backgroundColor: t.surface, borderColor: t.border, borderWidth: 1 },
        ]}
        accessibilityLabel={`${who}: ${message.body}`}
      >
        <Text style={{ color: mine ? t.onPrimary : t.text }}>{message.body}</Text>
      </View>
      {message.verification && <VerificationBadge verification={message.verification} />}
      {message.started_task && (
        <Pressable
          accessibilityRole="link"
          accessibilityLabel="Open the task this started"
          onPress={() =>
            router.push({ pathname: '/task/[id]', params: { id: message.started_task as string } })
          }
        >
          <Text style={{ color: t.primary, fontSize: 13 }}>Started a task. Open it</Text>
        </Pressable>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  earlier: { alignSelf: 'center', padding: 8 },
  flex: { flex: 1 },
  list: { padding: 12, gap: 8 },
  bottom: { flexGrow: 1, justifyContent: 'flex-end' },
  item: { maxWidth: '85%', gap: 2 },
  bubble: { borderRadius: 14, paddingVertical: 8, paddingHorizontal: 12 },
  composer: { flexDirection: 'row', alignItems: 'flex-end', gap: 8, padding: 8, borderTopWidth: 1 },
  input: { flex: 1, maxHeight: 140, borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
  send: { borderRadius: 10, paddingHorizontal: 16, paddingVertical: 10 },
  disabled: { opacity: 0.5 },
  error: { padding: 8, textAlign: 'center' },
  quick: { flexDirection: 'row', gap: 8, paddingHorizontal: 8, paddingTop: 8, borderTopWidth: 1 },
  chip: { borderWidth: 1, borderRadius: 16, paddingHorizontal: 12, paddingVertical: 6 },
});
