import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import type { Commitment, CommitmentMove, CommitmentPatch, CommitmentStatus } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { routeFor, sourceLabel } from '@/sources';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

const FILTERS: { label: string; value: CommitmentStatus }[] = [
  { label: 'Suggested', value: 'suggested' },
  { label: 'Open', value: 'open' },
  { label: 'Done', value: 'done' },
];

/** Who and which way, in plain words. A reminder (#74) names who it's about. */
export function promiseLine(c: Commitment): string {
  if (c.direction === 'self') return c.who ? `Reminder about ${c.who}` : 'Reminder';
  const who = c.who || 'someone (forgotten)';
  return c.direction === 'by_me' ? `You promised ${who}` : `${who} promised you`;
}

/** The due-date years the app accepts (#366 review): anything else is a typo. */
export const DUE_YEARS = { min: 1900, max: 2200 };

/**
 * A due date as typed: empty (no date) or a real YYYY-MM-DD date between
 * DUE_YEARS (#366). A past date is fine: it records something already late.
 * Returns the value to send, or undefined when it isn't a valid date.
 */
export function dueValue(text: string): string | null | undefined {
  const d = text.trim();
  if (!d) return null;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return undefined;
  const year = Number(d.slice(0, 4));
  if (year < DUE_YEARS.min || year > DUE_YEARS.max) return undefined;
  const parsed = new Date(`${d}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === d ? d : undefined;
}

/**
 * Commitments (#52, #59): suggestions to accept, edit or dismiss, and open
 * promises and reminders (#74) to complete, and done ones to reopen (#366).
 * Nothing counts until you accept it.
 */
export default function CommitmentsScreen() {
  const t = useTheme();
  const { call } = useAuth();
  const [filter, setFilter] = useState<CommitmentStatus>('suggested');
  const [error, setError] = useState<string | null>(null);
  const list = usePaged<Commitment, string>(filter, async (api, cursor) => {
    const page = await api.commitments({ status: filter, cursor });
    return { items: page.items, next: page.next_cursor };
  });

  async function act(c: Commitment, action: CommitmentMove) {
    try {
      await call((api) => api.moveCommitment(c.id, action));
      setError(null);
      list.remove((x) => x.id === c.id);
    } catch (err) {
      setError(errorText(err).replace("Couldn't load", "Couldn't update"));
    }
  }

  /** True when saved; the card leaves edit mode only then. */
  async function save(c: Commitment, what: string, who: string, due: string | null): Promise<boolean> {
    try {
      // A reminder may name nobody; an empty who is left unchanged. The due
      // date is sent only when it changed; empty clears it (#366).
      const patch: CommitmentPatch = who ? { what, who } : { what };
      if (due !== (c.due ?? null)) patch.due = due;
      const updated = await call((api) => api.editCommitment(c.id, patch));
      setError(null);
      list.replace((x) => x.id === c.id, updated);
      return true;
    } catch (err) {
      setError(errorText(err).replace("Couldn't load", "Couldn't save"));
      return false;
    }
  }

  const header = (
    <View style={styles.header}>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      <View style={styles.row} accessibilityRole="tablist">
        {FILTERS.map((f) => (
          <Pressable
            key={f.value}
            accessibilityRole="tab"
            accessibilityState={{ selected: filter === f.value }}
            onPress={() => setFilter(f.value)}
            style={[styles.chip, { borderColor: filter === f.value ? t.primary : t.border }]}
          >
            <Text style={{ color: filter === f.value ? t.primary : t.muted }}>{f.label}</Text>
          </Pressable>
        ))}
      </View>
    </View>
  );

  return (
    <Screen>
      <PagedList
        list={list}
        header={header}
        keyOf={(c) => c.id}
        emptyTitle={filter === 'suggested' ? 'No suggestions waiting' : `No ${filter} items`}
        emptyBody="Promises and reminders from chat show up here as suggestions."
        render={(c) => <CommitmentCard c={c} onAct={act} onSave={save} />}
      />
    </Screen>
  );
}

function CommitmentCard({
  c,
  onAct,
  onSave,
}: {
  c: Commitment;
  onAct: (c: Commitment, action: CommitmentMove) => void;
  onSave: (c: Commitment, what: string, who: string, due: string | null) => Promise<boolean>;
}) {
  const t = useTheme();
  const router = useRouter();
  const [editing, setEditing] = useState(false);
  const [what, setWhat] = useState(c.what);
  const [who, setWho] = useState(c.who);
  const [due, setDue] = useState(c.due ?? '');
  const dueOk = dueValue(due) !== undefined;
  const [saving, setSaving] = useState(false);
  const route = routeFor(c.source?.link ?? null);

  return (
    <Card>
      {editing ? (
        <View style={styles.edit}>
          <TextInput
            accessibilityLabel={c.direction === 'self' ? 'Reminder' : 'What was promised'}
            value={what}
            maxLength={300}
            onChangeText={setWhat}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <TextInput
            accessibilityLabel="Who"
            value={who}
            maxLength={120}
            onChangeText={setWho}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <TextInput
            accessibilityLabel="Due date"
            placeholder="Due date (YYYY-MM-DD), or empty for none"
            placeholderTextColor={t.muted}
            value={due}
            maxLength={10}
            onChangeText={setDue}
            style={[styles.input, { color: t.text, borderColor: dueOk ? t.border : t.danger }]}
          />
          {!dueOk && (
            <Text accessibilityRole="alert" style={{ color: t.danger, fontSize: 13 }}>
              Use a date like 2026-12-31 (years {DUE_YEARS.min} to {DUE_YEARS.max}), or leave it
              empty.
            </Text>
          )}
        </View>
      ) : (
        <>
          <CardTitle>{c.what}</CardTitle>
          <CardMeta>
            {promiseLine(c)}
            {c.due ? `, due ${c.due}` : ''}
          </CardMeta>
        </>
      )}
      <View style={styles.row}>
        <Badge label={c.status} tone={c.status === 'open' ? 'warn' : c.status === 'done' ? 'ok' : 'neutral'} />
        {c.possible_duplicate_of && <Badge label="possible duplicate" tone="warn" />}
      </View>
      {route ? (
        <Pressable accessibilityRole="link" onPress={() => router.push(route as never)}>
          <Text style={{ color: t.primary, fontSize: 13 }}>From: {sourceLabel(c.source?.kind ?? null)}</Text>
        </Pressable>
      ) : (
        <CardMeta>From: {sourceLabel(null)}</CardMeta>
      )}
      <View style={styles.row}>
        {editing ? (
          <>
            <Action
              label="Save"
              disabled={saving || !what.trim() || (c.direction !== 'self' && !who.trim()) || !dueOk}
              onPress={() => {
                // Leave edit mode only once it saved: on an error the
                // owner's edits stay in the fields (#366 review).
                setSaving(true);
                void onSave(c, what.trim(), who.trim(), dueValue(due) ?? null).then((ok) => {
                  setSaving(false);
                  if (ok) setEditing(false);
                });
              }}
            />
            <Action
              label="Cancel"
              onPress={() => {
                // Back to what's saved, so the next Edit starts clean.
                setWhat(c.what);
                setWho(c.who);
                setDue(c.due ?? '');
                setEditing(false);
              }}
            />
          </>
        ) : (
          <>
            {c.status === 'suggested' && <Action label="Accept" onPress={() => onAct(c, 'accept')} />}
            {c.status === 'open' && <Action label="Complete" onPress={() => onAct(c, 'complete')} />}
            {c.status === 'done' && <Action label="Reopen" onPress={() => onAct(c, 'reopen')} />}
            {(c.status === 'suggested' || c.status === 'open') && (
              <>
                <Action label="Edit" onPress={() => setEditing(true)} />
                <Action label="Dismiss" onPress={() => onAct(c, 'dismiss')} />
              </>
            )}
          </>
        )}
      </View>
    </Card>
  );
}

export function Action({
  label,
  onPress,
  disabled,
}: {
  label: string;
  onPress: () => void;
  disabled?: boolean;
}) {
  const t = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      disabled={disabled}
      onPress={onPress}
      style={[styles.action, { borderColor: t.border }, disabled && styles.disabled]}
    >
      <Text style={{ color: t.primary, fontWeight: '600' }}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  header: { gap: 8, marginBottom: 4 },
  row: { flexDirection: 'row', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
  chip: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 12, paddingVertical: 4 },
  edit: { gap: 6 },
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
  action: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 6 },
  disabled: { opacity: 0.5 },
});
