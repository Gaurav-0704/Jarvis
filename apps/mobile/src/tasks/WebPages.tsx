import { useCallback, useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import { ApiError, type WebPage } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

export const WEB_HELP =
  'Paste up to five page links, one per line. You approve them in one card with ' +
  'your passkey; only then are they fetched. Links inside those pages are never opened.';

/** How long page text is kept: the instance's setting, from the server. */
export function retentionLine(days: number | null): string {
  return days == null
    ? ''
    : `Page text is deleted after ${days} day${days === 1 ? '' : 's'}, or when you delete it here.`;
}

export const MAX_PAGES = 5;

const REFUSED: Record<string, string> = {
  url_scheme: 'Only https links can be read.',
  url_query: "Links with a '?' part can't be read: it can carry data out.",
  url_fragment: "Remove the '#' part of the link.",
  url_userinfo: "Links with a name or password in them can't be read.",
  url_port: "Links with a port number can't be read.",
  url_ip_literal: 'Use the site name, not a number address.',
  url_idn_host: "Sites with non-Latin names can't be read yet (look-alike risk).",
  url_host_reserved: 'That site is one the assistant already uses for something else.',
  url_host_form: "That doesn't look like a site name.",
  url_path_form: "That link's path can't be read (encoded or dot parts).",
  url_form: "That doesn't look like a plain link.",
  url_duplicate: 'The same link is in the list twice.',
  url_dlp: 'That link contains something sensitive.',
};

const PAGE_ERROR: Record<string, string> = {
  content_type: 'not a web page or plain text',
  too_large: 'too large',
  blocked: 'refused (it redirected or was not allowed)',
  unreachable: "couldn't be reached",
  timeout: 'took too long',
};

function proposeError(err: unknown): string {
  if (err instanceof ApiError && err.status === 422) {
    return REFUSED[err.detail] ?? 'One of those links was refused.';
  }
  return errorText(err);
}

function pageNote(p: WebPage): string {
  if (p.status === 'purged') return 'text deleted';
  if (p.status === 'fetched') {
    const hidden = p.flags.some((f) => f.startsWith('hidden:'));
    return `read, ${p.chars} characters${hidden ? ', hidden text removed' : ''}`;
  }
  const error = p.error ?? '';
  if (error.startsWith('http_')) return `failed (the site answered ${error.slice(5)})`;
  return `failed (${PAGE_ERROR[error] ?? 'error'})`;
}

/**
 * Web pages for a Business task (Phase 5 slice 3, ADR 0028): the owner
 * names pages and proposes them; the card in Approvals is where they are
 * signed. Fetched pages are listed by address and status only: their text
 * is untrusted and stays on the server for the quarantined reader.
 */
export function WebPages({ taskId }: { taskId: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [pages, setPages] = useState<WebPage[]>([]);
  const [text, setText] = useState('');
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [days, setDays] = useState<number | null>(null);
  const [confirming, setConfirming] = useState(false);

  const load = useCallback(
    () =>
      call((api) => api.webPages(taskId))
        .then((r) => {
          setPages(r.items);
          setDays(r.retention_days);
        })
        .catch((err: unknown) => setError(errorText(err))),
    [call, taskId],
  );

  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  const urls = text
    .split('\n')
    .map((u) => u.trim())
    .filter(Boolean);

  async function purge() {
    setError(null);
    try {
      const r = await call((api) => api.purgeWebPages(taskId));
      setNote(`Deleted the text of ${r.purged} page${r.purged === 1 ? '' : 's'}.`);
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  }

  async function propose() {
    setError(null);
    setNote(null);
    if (urls.length === 0 || urls.length > MAX_PAGES) {
      setError(`Paste between 1 and ${MAX_PAGES} links.`);
      return;
    }
    setBusy(true);
    try {
      const r = await call((api) => api.proposeWebFetch(urls, taskId));
      setText('');
      setNote(
        `Approval requested for ${r.urls.length} page${r.urls.length === 1 ? '' : 's'}. ` +
          'Open Approvals to check the links and approve with your passkey.',
      );
    } catch (err) {
      setError(proposeError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardTitle>Web pages</CardTitle>
      <CardMeta>{WEB_HELP}</CardMeta>
      {days != null && <CardMeta>{retentionLine(days)}</CardMeta>}
      <TextInput
        accessibilityLabel="Page links"
        multiline
        autoCapitalize="none"
        autoCorrect={false}
        value={text}
        onChangeText={setText}
        placeholder="One page link per line"
        placeholderTextColor={t.muted}
        style={[styles.input, { color: t.text, borderColor: t.border }]}
      />
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Ask to read these pages"
        disabled={busy}
        onPress={() => void propose()}
      >
        <Text style={{ color: t.primary, fontWeight: '600' }}>Ask to read these pages</Text>
      </Pressable>
      {note && <Text style={{ color: t.muted }}>{note}</Text>}
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      {pages.some((p) => p.status === 'fetched') &&
        (confirming ? (
          // It can't be undone: one more tap (review of #326).
          <View style={styles.row}>
            <Text style={{ color: t.text }}>{"Delete the text of these pages? This can't be undone."}</Text>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Yes, delete"
              onPress={() => {
                setConfirming(false);
                void purge();
              }}
            >
              <Text style={{ color: t.danger, fontWeight: '600' }}>Yes, delete</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Keep them"
              onPress={() => setConfirming(false)}
            >
              <Text style={{ color: t.primary, fontWeight: '600' }}>Keep them</Text>
            </Pressable>
          </View>
        ) : (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Delete page text"
            onPress={() => setConfirming(true)}
          >
            <Text style={{ color: t.danger, fontWeight: '600' }}>Delete page text</Text>
          </Pressable>
        ))}
      {pages.map((p) => (
        <View key={p.id} style={styles.row}>
          <Badge
            label={p.status === 'fetched' ? 'read' : p.status === 'purged' ? 'deleted' : 'failed'}
          />
          <Text selectable style={{ color: t.text, flexShrink: 1 }}>
            {p.url}
          </Text>
          <Text style={{ color: t.muted }}>{pageNote(p)}</Text>
        </View>
      ))}
    </Card>
  );
}

const styles = StyleSheet.create({
  input: { borderWidth: 1, borderRadius: 6, padding: 8, minHeight: 64 },
  row: { gap: 4, paddingTop: 6 },
});
