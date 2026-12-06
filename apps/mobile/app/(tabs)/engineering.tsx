import { useState } from 'react';
import { Platform, Pressable, StyleSheet, Text, View } from 'react-native';

import type { EngineeringItem } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

/** Shown at the top: nothing here changes the assistant on its own. */
export const ENGINEERING_NOTE =
  'Fixes and features you asked for. Nothing here changes the assistant: copy a ' +
  'prompt into Claude Code and run it yourself.';
export const OWNER_ONLY_TEXT =
  'Touches a protected part of the assistant. No ready-to-run prompt: this one ' +
  'is for your own review.';

/**
 * Engineering items (Phase 7, #212): a GitHub issue draft and a Claude Code
 * prompt per request. Copy (web) and Discard only; there is no file, send
 * or run control (filing the issue is slice 2, through an approval).
 */
export default function EngineeringScreen() {
  const t = useTheme();
  const list = usePaged<EngineeringItem, string>(
    'engineering',
    async (api, cursor) => {
      const page = await api.engineeringItems(cursor);
      return { items: page.items, next: page.next_cursor };
    },
    (i) => i.id,
  );
  return (
    <Screen>
      <PagedList
        list={list}
        header={<Text style={[styles.note, { color: t.muted }]}>{ENGINEERING_NOTE}</Text>}
        keyOf={(i) => i.id}
        emptyTitle="No engineering items yet"
        emptyBody="Ask in chat for a fix or a feature to the assistant. A checked draft shows up here."
        render={(i) => <ItemCard item={i} onGone={() => list.remove((x) => x.id === i.id)} />}
      />
    </Screen>
  );
}

function ItemCard({ item, onGone }: { item: EngineeringItem; onGone(): void }) {
  const t = useTheme();
  const { call } = useAuth();
  const [note, setNote] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function copy() {
    const clip = typeof navigator !== 'undefined' ? navigator.clipboard : undefined;
    if (!item.prompt || !clip) {
      setNote('Open the prompt and select the text to copy it.');
      return;
    }
    try {
      await clip.writeText(item.prompt);
      setNote('Prompt copied. Paste it into Claude Code.');
    } catch {
      setNote('Open the prompt and select the text to copy it.');
    }
  }

  async function discard() {
    try {
      await call((api) => api.discardEngineeringItem(item.id));
      onGone();
    } catch (err) {
      setNote(errorText(err).replace("Couldn't load", "Couldn't discard"));
    }
  }

  return (
    <Card accessibilityLabel={`Engineering item: ${item.title}`}>
      <CardTitle>{item.title}</CardTitle>
      <CardMeta>{item.kind === 'fix' ? 'Fix' : 'Feature'}</CardMeta>
      {item.owner_only && <Badge label="owner-only review" tone="warn" />}
      <Text selectable style={{ color: t.text }}>
        {item.issue_body}
      </Text>
      {item.owner_only ? (
        <Text style={{ color: t.muted }}>{OWNER_ONLY_TEXT}</Text>
      ) : (
        open && (
          <Text selectable accessibilityLabel="Claude Code prompt" style={[styles.prompt, { color: t.text, borderColor: t.border }]}>
            {item.prompt}
          </Text>
        )
      )}
      <View style={styles.row}>
        {!item.owner_only && (
          <Action label={open ? 'Hide prompt' : 'Show prompt'} onPress={() => setOpen(!open)} />
        )}
        {!item.owner_only && Platform.OS === 'web' && (
          <Action label="Copy prompt" onPress={() => void copy()} />
        )}
        {confirming ? (
          <>
            <Action label="Yes, discard" onPress={() => void discard()} danger />
            <Action label="Keep it" onPress={() => setConfirming(false)} />
          </>
        ) : (
          <Action label="Discard" onPress={() => setConfirming(true)} danger />
        )}
      </View>
      {note && (
        <Text accessibilityRole="alert" style={{ color: t.muted }}>
          {note}
        </Text>
      )}
    </Card>
  );
}

function Action({ label, onPress, danger }: { label: string; onPress(): void; danger?: boolean }) {
  const t = useTheme();
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress}>
      <Text style={{ color: danger ? t.danger : t.primary, fontWeight: '600' }}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  note: { marginBottom: 4 },
  row: { flexDirection: 'row', gap: 16, marginTop: 6 },
  prompt: { borderWidth: 1, borderRadius: 10, padding: 8, fontFamily: 'monospace', fontSize: 12 },
});
