import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import { appHref } from '@/navigation';
import { usePageTitle } from '@/pageTitle';
import type { Fact, PersonCard } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { ApiError } from '@/api/client';
import { Button } from '@/components/Button';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';
import { notifyRemoved } from '@/removed';
import { actionError, errorText } from '@/usePaged';

import { Action, promiseLine } from '../(tabs)/commitments';

export const FORGET_HELP =
  'Forget deletes this card and everything on it, and removes the name from ' +
  'your commitments, held-back items and task titles and scopes. Messages ' +
  'already in your threads aren’t rewritten. It needs a passkey check and ' +
  'can’t be undone.';

/** What each removal asks before it runs (#627): what goes, and that it
 * can't be undone. */
export const DELETE_CONFIRM =
  'Delete this card? Its facts go with it; the name stays in your commitments and tasks. You can’t undo this.';
export const FORGET_CONFIRM =
  'Forget this person? The card, its facts and the name in your commitments, held-back items and task titles are deleted. You can’t undo this.';

function factLine(f: Fact): string {
  if (f.kind === 'want') return `Wants: ${f.text}`;
  const when = `${String(f.month).padStart(2, '0')}-${String(f.day).padStart(2, '0')}`;
  return `${f.text} on ${f.year ? `${f.year}-` : ''}${when}`;
}

/** One person's card (#53, #59): facts to accept or dismiss, open promises. */
export default function PersonScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const t = useTheme();
  const back = useBackFallback('/people'); // after a reload, Back opens the tab (#380)
  usePageTitle('Person'); // generic: no personal data in the browser tab (#382)
  const router = useRouter();
  const { call } = useAuth();
  const [card, setCard] = useState<PersonCard | null>(null);
  const [error, setError] = useState<string | null>(null);
  // A card deleted elsewhere (another device, or a stale link): say so,
  // with a way back, instead of an error to retry (#627).
  const [gone, setGone] = useState(false);
  const [confirming, setConfirming] = useState<'delete' | 'forget' | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      call((api) => api.personCard(id))
        .then(setCard)
        .catch((err: unknown) => {
          if (err instanceof ApiError && err.status === 404) setGone(true);
          else setError(errorText(err));
        }),
    [call, id],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function act(run: () => Promise<unknown>, done?: () => void) {
    try {
      await run();
      setError(null);
      if (done) done();
      else await load();
    } catch (err) {
      setError(actionError(err, 'update'));
      if (err instanceof ApiError && err.status === 404) setGone(true);
    }
  }

  async function remove(kind: 'delete' | 'forget', personId: string) {
    setBusy(true);
    await act(
      () =>
        kind === 'forget'
          ? call((api) => api.forgetPerson(personId))
          : call((api) => api.deletePerson(personId)),
      () => {
        notifyRemoved('person', personId); // the People list drops it now
        router.back();
      },
    );
    setBusy(false);
    setConfirming(null);
  }

  return (
    <Screen>
      <Stack.Screen
        options={{
          headerShown: true,
          title: card?.person.name ?? 'Person',
          ...back,
          headerStyle: { backgroundColor: t.surface },
          headerTintColor: t.text,
        }}
      />
      {gone ? (
        <EmptyState
          title="This person was removed"
          body="The card was deleted, here or on another device."
          action={{ label: 'Back to People', onPress: () => router.replace(appHref('/people') as never) }}
        />
      ) : (
        <ScrollView contentContainerStyle={styles.content}>
          {error && (
            <Text accessibilityRole="alert" style={{ color: t.danger }}>
              {error}
            </Text>
          )}
          {card && (
            <>
              <Text style={[styles.heading, { color: t.text }]}>Facts</Text>
              {card.facts.length === 0 && <Text style={{ color: t.muted }}>Nothing noted yet.</Text>}
              {card.facts.map((f) => (
                <Card key={f.id}>
                  <CardTitle>{factLine(f)}</CardTitle>
                  <View style={styles.row}>
                    <Badge label={f.status} tone={f.status === 'accepted' ? 'ok' : 'neutral'} />
                    {f.possible_duplicate_of && <Badge label="possible duplicate" tone="warn" />}
                  </View>
                  <View style={styles.row}>
                    {f.status === 'suggested' && (
                      <Action
                        label="Accept fact"
                        onPress={() => void act(() => call((api) => api.moveFact(f.id, 'accept')))}
                      />
                    )}
                    <Action
                      label="Dismiss fact"
                      onPress={() => void act(() => call((api) => api.moveFact(f.id, 'dismiss')))}
                    />
                  </View>
                </Card>
              ))}

              <Text style={[styles.heading, { color: t.text }]}>Commitments</Text>
              {card.commitments.length === 0 && (
                <Text style={{ color: t.muted }}>No open promises with them.</Text>
              )}
              {card.commitments.map((c) => (
                <Card key={c.id}>
                  <CardTitle>{c.what}</CardTitle>
                  <CardMeta>
                    {promiseLine(c)}
                    {c.due ? `, due ${c.due}` : ''}
                  </CardMeta>
                  <Badge label={c.status} />
                </Card>
              ))}

              <Text style={[styles.heading, { color: t.text }]}>Remove</Text>
              <Text style={{ color: t.muted }}>{FORGET_HELP}</Text>
              {confirming ? (
                <View style={styles.confirm}>
                  <Text accessibilityRole="alert" style={{ color: t.text }}>
                    {confirming === 'forget' ? FORGET_CONFIRM : DELETE_CONFIRM}
                  </Text>
                  <View style={styles.row}>
                    <Button
                      label={confirming === 'forget' ? 'Yes, forget' : 'Yes, delete'}
                      tone="danger"
                      disabled={busy}
                      onPress={() => void remove(confirming, card.person.id)}
                    />
                    <Button
                      label="Keep"
                      tone="secondary"
                      disabled={busy}
                      onPress={() => setConfirming(null)}
                    />
                  </View>
                </View>
              ) : (
                <View style={styles.row}>
                  <Action label="Delete card" onPress={() => setConfirming('delete')} />
                  <Action label="Forget this person" onPress={() => setConfirming('forget')} />
                </View>
              )}
            </>
          )}
        </ScrollView>
      )}
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.md, gap: space.sm },
  heading: { ...type.headline, marginTop: space.sm },
  confirm: { gap: space.sm },
  row: { flexDirection: 'row', gap: space.sm, alignItems: 'center', flexWrap: 'wrap' },
});
