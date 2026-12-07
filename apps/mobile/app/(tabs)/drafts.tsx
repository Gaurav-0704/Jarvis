import { useState } from 'react';
import { Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import type { Draft } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

export const KIND_LABEL: Record<Draft['kind'], string> = {
  post: 'Post',
  email: 'Email',
  article: 'Article',
  page_copy: 'Page copy',
  outline: 'Outline',
};

/** Shown at the top: drafts never leave the app on their own (#138). */
export const DRAFTS_NOTE =
  'Drafts stay here. Nothing is posted or sent: copy one out and use it yourself.';

/**
 * Asked before a draft is discarded (#368). The row stays on the server as
 * discarded, but the app has no way to bring it back.
 */
export const DISCARD_CONFIRM = 'Discard this draft? You can’t undo this here.';

/**
 * Marketing & Content drafts (#138). Each can be edited (or the edit
 * cancelled), copied or discarded, after a confirmation (#368). There is
 * deliberately no send, post, publish or schedule control (owner decision
 * 2026-12-05).
 */
export default function DraftsScreen() {
  const t = useTheme();
  const list = usePaged<Draft, string>(
    'drafts',
    async (api, cursor) => {
      const page = await api.drafts(cursor);
      return { items: page.items, next: page.next_cursor };
    },
    (d) => d.id,
  );
  return (
    <Screen>
      <PagedList
        list={list}
        header={<Text style={[styles.note, { color: t.muted }]}>{DRAFTS_NOTE}</Text>}
        keyOf={(d) => d.id}
        emptyTitle="No drafts yet"
        emptyBody="Ask for a post, email or page in chat. Drafts show up here once they're checked."
        render={(d) => <DraftCard draft={d} onGone={() => list.remove((x) => x.id === d.id)} />}
      />
    </Screen>
  );
}

function DraftCard({ draft, onGone }: { draft: Draft; onGone(): void }) {
  const t = useTheme();
  const { call } = useAuth();
  const [current, setCurrent] = useState(draft);
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [body, setBody] = useState(draft.body);
  const [note, setNote] = useState<string | null>(null);
  const where = [current.audience, current.channel].filter(Boolean).join(' · ');

  async function save() {
    try {
      setCurrent(await call((api) => api.editDraft(current.id, { body })));
      setEditing(false);
      setNote(null);
    } catch (err) {
      setNote(errorText(err).replace("Couldn't load", "Couldn't save"));
    }
  }

  function cancel() {
    setBody(current.body); // back to what's saved
    setEditing(false);
  }

  async function discard() {
    if (discarding) return; // a double tap sends one request (#368 review)
    setDiscarding(true);
    try {
      await call((api) => api.discardDraft(current.id));
      onGone();
    } catch (err) {
      setConfirming(false);
      setNote(errorText(err).replace("Couldn't load", "Couldn't discard"));
    } finally {
      setDiscarding(false);
    }
  }

  async function copy() {
    // Web only: on a phone the text is selectable instead.
    const clip = typeof navigator !== 'undefined' ? navigator.clipboard : undefined;
    if (!clip) {
      setNote('Select the text to copy it.');
      return;
    }
    try {
      await clip.writeText(current.body);
      setNote('Copied.');
    } catch {
      setNote('Select the text to copy it.');
    }
  }

  return (
    <Card accessibilityLabel={`Draft: ${current.title}`}>
      <CardTitle>{current.title}</CardTitle>
      <CardMeta>
        {KIND_LABEL[current.kind]}
        {where ? ` · ${where}` : ''}
      </CardMeta>
      {current.edited && <Badge label="edited after checking" tone="warn" />}
      {editing ? (
        <TextInput
          accessibilityLabel="Draft text"
          multiline
          value={body}
          maxLength={8000}
          onChangeText={setBody}
          style={[styles.input, { color: t.text, borderColor: t.border }]}
        />
      ) : (
        <Text selectable style={{ color: t.text }}>
          {current.body}
        </Text>
      )}
      {confirming ? (
        <View style={styles.confirm}>
          <Text accessibilityRole="alert" style={{ color: t.text }}>
            {DISCARD_CONFIRM}
          </Text>
          <View style={styles.row}>
            <Action label="Yes, discard" onPress={() => void discard()} disabled={discarding} danger />
            <Action label="Keep it" onPress={() => setConfirming(false)} disabled={discarding} />
          </View>
        </View>
      ) : (
        <View style={styles.row}>
          {editing ? (
            <>
              <Action label="Save" onPress={() => void save()} disabled={!body.trim()} />
              <Action label="Cancel" onPress={cancel} />
            </>
          ) : (
            <Action label="Edit" onPress={() => setEditing(true)} />
          )}
          {Platform.OS === 'web' && <Action label="Copy" onPress={() => void copy()} />}
          <Action label="Discard" onPress={() => setConfirming(true)} danger />
        </View>
      )}
      {note && (
        <Text accessibilityRole="alert" style={{ color: t.muted }}>
          {note}
        </Text>
      )}
    </Card>
  );
}

function Action({
  label,
  onPress,
  disabled,
  danger,
}: {
  label: string;
  onPress(): void;
  disabled?: boolean;
  danger?: boolean;
}) {
  const t = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      disabled={disabled}
      onPress={onPress}
      style={disabled ? styles.disabled : undefined}
    >
      <Text style={{ color: danger ? t.danger : t.primary, fontWeight: '600' }}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  note: { marginBottom: 4 },
  row: { flexDirection: 'row', gap: 16, marginTop: 6 },
  confirm: { gap: 4, marginTop: 6 },
  input: { borderWidth: 1, borderRadius: 10, padding: 8, minHeight: 120 },
  disabled: { opacity: 0.5 },
});
