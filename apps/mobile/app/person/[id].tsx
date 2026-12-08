import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import { usePageTitle } from '@/pageTitle';
import type { Fact, PersonCard } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

import { Action, promiseLine } from '../(tabs)/commitments';

export const FORGET_HELP =
  'Forget deletes this card and everything on it, and removes the name from ' +
  'your commitments, held-back items and task titles and scopes. Messages ' +
  'already in your threads aren’t rewritten. It needs a passkey check and ' +
  'can’t be undone.';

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

  const load = useCallback(
    () =>
      call((api) => api.personCard(id))
        .then(setCard)
        .catch((err: unknown) => setError(errorText(err))),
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
      setError(errorText(err).replace("Couldn't load", "Couldn't update"));
    }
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
            <View style={styles.row}>
              <Action
                label="Delete card"
                onPress={() =>
                  void act(
                    () => call((api) => api.deletePerson(card.person.id)),
                    () => router.back(),
                  )
                }
              />
              <Action
                label="Forget this person"
                onPress={() =>
                  void act(
                    () => call((api) => api.forgetPerson(card.person.id)),
                    () => router.back(),
                  )
                }
              />
            </View>
          </>
        )}
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { padding: 12, gap: 8 },
  heading: { fontSize: 16, fontWeight: '700', marginTop: 8 },
  row: { flexDirection: 'row', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
});
