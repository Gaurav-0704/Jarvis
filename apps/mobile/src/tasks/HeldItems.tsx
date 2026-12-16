import { useCallback, useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { HeldItem } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { actionError, errorText, staleItem } from '@/usePaged';

export const HELD_HELP =
  'Held back because it was outside what you asked for. Nothing here is saved ' +
  'unless you add it yourself.';

const REASON: Record<HeldItem['reason'], string> = {
  kind_not_in_scope: 'not the kind of item you asked for',
  person_not_in_scope: 'about someone this task isn’t about',
};

/**
 * Items the scope guard held back in a task (#58). Only you can add or
 * dismiss them; nothing is released automatically.
 */
export function HeldItems({ taskId }: { taskId: string }) {
  const t = useTheme();
  const { call } = useAuth();
  const [items, setItems] = useState<HeldItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      call((api) => api.heldItems(taskId))
        .then(setItems)
        .catch((err: unknown) => setError(errorText(err))),
    [call, taskId],
  );

  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  async function decide(item: HeldItem, action: 'release' | 'dismiss') {
    try {
      await call((api) => api.decideHeld(item.id, action));
      setError(null);
      await load();
    } catch (err) {
      setError(actionError(err, 'update'));
      if (staleItem(err)) void load();
    }
  }

  const waiting = items.filter((i) => i.status === 'held');
  if (waiting.length === 0 && !error) return null;

  return (
    <View style={[styles.box, { borderColor: t.border }]}>
      <Text style={[styles.heading, { color: t.text }]}>Held back ({waiting.length})</Text>
      <Text style={{ color: t.muted, fontSize: 13 }}>{HELD_HELP}</Text>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      {waiting.map((item) => (
        <Card key={item.id}>
          <CardTitle>
            {item.text}
            {item.who ? ` (${item.who})` : ''}
          </CardTitle>
          <CardMeta>
            {item.kind}
            {item.due ? `, ${item.due}` : ''}. {REASON[item.reason]}
          </CardMeta>
          <Badge label="held" tone="warn" />
          <View style={styles.row}>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Add it anyway: ${item.text}`}
              onPress={() => void decide(item, 'release')}
            >
              <Text style={{ color: t.primary, fontWeight: '600' }}>Add it anyway</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Dismiss: ${item.text}`}
              onPress={() => void decide(item, 'dismiss')}
            >
              <Text style={{ color: t.muted, fontWeight: '600' }}>Dismiss</Text>
            </Pressable>
          </View>
        </Card>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6, padding: 12, borderBottomWidth: 1 },
  heading: { fontSize: 15, fontWeight: '700' },
  row: { flexDirection: 'row', gap: 16, marginTop: 4 },
});
