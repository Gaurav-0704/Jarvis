import { useEffect, useState } from 'react';
import { Platform, Pressable, StyleSheet, Text, View } from 'react-native';

import { ApiError, type EngineeringItem, type GitHubStatus } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { SafeMarkdown } from '@/text/SafeMarkdown';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

/** Shown at the top: nothing here changes the assistant on its own. */
export const ENGINEERING_NOTE =
  'Fixes and features you asked for. Nothing here changes the assistant: copy a ' +
  'prompt into Claude Code and run it yourself.';
export const FILE_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is filed until then.';
export const FILED_WITHOUT_LABEL =
  'Already filed on GitHub without its label: check the repo.';
export const NOT_SET_UP =
  "GitHub filing isn't set up on this instance (the repository, token and operator are set in config).";
export const OWNER_ONLY_TEXT =
  'Touches a protected part of the assistant. No ready-to-run prompt: this one ' +
  'is for your own review.';

/**
 * Engineering items (Phase 7, #212, #214): a GitHub issue draft and a Claude
 * Code prompt per request. Copy (web), Discard, and, for the instance
 * operator, File on GitHub: that only asks for an approval; the executor
 * files after the owner's passkey (ADR 0040). There is no send or run.
 */
export default function EngineeringScreen() {
  const t = useTheme();
  const { call } = useAuth();
  const [filed, setFiled] = useState(false);
  const [github, setGithub] = useState<GitHubStatus | null>(null);
  useEffect(() => {
    call((api) => api.githubStatus())
      .then(setGithub)
      .catch(() => setGithub(null));
  }, [call]);
  const list = usePaged<EngineeringItem, string>(
    filed ? 'engineering:filed' : 'engineering',
    async (api, cursor) => {
      const page = await api.engineeringItems(cursor, filed ? 'filed' : 'draft');
      return { items: page.items, next: page.next_cursor };
    },
    (i) => i.id,
  );
  const header = (
    <View>
      <Text style={[styles.note, { color: t.muted }]}>{ENGINEERING_NOTE}</Text>
      {github && (
        <Text style={[styles.note, { color: t.muted }]}>
          {github.configured ? `GitHub filing: ${github.repo ?? ''}` : NOT_SET_UP}
        </Text>
      )}
      <Action label={filed ? 'Show drafts' : 'Show filed'} onPress={() => setFiled(!filed)} />
    </View>
  );
  return (
    <Screen>
      <PagedList
        list={list}
        header={header}
        keyOf={(i) => i.id}
        emptyTitle={filed ? 'Nothing filed yet' : 'No engineering items yet'}
        emptyBody="Ask in chat for a fix or a feature to the assistant. A checked draft shows up here."
        render={(i) => (
          <ItemCard
            item={i}
            canFile={Boolean(github?.can_file)}
            onGone={() => list.remove((x) => x.id === i.id)}
          />
        )}
      />
    </Screen>
  );
}

function ItemCard({
  item,
  canFile,
  onGone,
}: {
  item: EngineeringItem;
  canFile: boolean;
  onGone(): void;
}) {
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

  async function file() {
    try {
      await call((api) => api.fileEngineeringItem(item.id));
      setNote(FILE_NOTE);
    } catch (err) {
      if (err instanceof ApiError && err.detail === 'already_proposed') {
        setNote('Already waiting for your approval in Approvals.');
      } else if (err instanceof ApiError && err.detail === 'filed_without_label') {
        setNote(FILED_WITHOUT_LABEL);
      } else {
        setNote(errorText(err).replace("Couldn't load", "Couldn't ask to file"));
      }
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
      {/* The issue body is Markdown: a safe subset, no HTML or links (#364). */}
      <SafeMarkdown text={item.issue_body} />
      {item.owner_only ? (
        <Text style={{ color: t.muted }}>{OWNER_ONLY_TEXT}</Text>
      ) : (
        open && (
          <Text selectable accessibilityLabel="Claude Code prompt" style={[styles.prompt, { color: t.text, borderColor: t.border }]}>
            {item.prompt}
          </Text>
        )
      )}
      {item.status === 'filed' && item.issue_number != null && (
        // The app never opens links (#68): the address is shown to copy.
        <Text selectable style={{ color: t.text }}>
          Filed as #{item.issue_number}
          {item.issue_url ? ` (${item.issue_url})` : ''}
        </Text>
      )}
      <View style={styles.row}>
        {item.status === 'draft' && canFile && (
          <Action label="File on GitHub" onPress={() => void file()} />
        )}
        {!item.owner_only && (
          <Action label={open ? 'Hide prompt' : 'Show prompt'} onPress={() => setOpen(!open)} />
        )}
        {!item.owner_only && Platform.OS === 'web' && (
          <Action label="Copy prompt" onPress={() => void copy()} />
        )}
        {item.status !== 'draft' ? null : confirming ? (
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
