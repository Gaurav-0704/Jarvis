import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';

import type { Person } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { useRemoved } from '@/removed';
import { useTheme } from '@/theme';
import { errorText, usePaged } from '@/usePaged';

/** People cards (#53, #59). Cards named only by an agent show "suggested". */
export default function PeopleScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const list = usePaged<Person, string>('people', async (api, cursor) => {
    const page = await api.people(cursor);
    return { items: page.items, next: page.next_cursor };
  });
  // A card deleted or forgotten on its own page leaves the list at once (#627).
  useRemoved('person', (id) => list.remove((p) => p.id === id));

  async function add() {
    const clean = name.trim();
    if (!clean) return;
    try {
      const person = await call((api) => api.addPerson(clean));
      setName('');
      setError(null);
      list.remove((p) => p.id === person.id);
      list.prepend([person]);
    } catch (err) {
      setError(errorText(err).replace("Couldn't load", "Couldn't add the person"));
    }
  }

  const header = (
    <View style={styles.header}>
      <View style={styles.row}>
        <TextInput
          accessibilityLabel="Add a person"
          placeholder="Add a person"
          placeholderTextColor={t.muted}
          value={name}
          maxLength={120}
          onChangeText={setName}
          onSubmitEditing={() => void add()}
          style={[styles.input, { color: t.text, borderColor: t.border }]}
        />
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Add"
          disabled={!name.trim()}
          onPress={() => void add()}
          style={[styles.add, { backgroundColor: t.primary }, !name.trim() && styles.disabled]}
        >
          <Text style={{ color: t.onPrimary, fontWeight: '600' }}>Add</Text>
        </Pressable>
      </View>
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
    </View>
  );

  return (
    <Screen>
      <PagedList
        riseIn
        list={list}
        header={header}
        keyOf={(p) => p.id}
        emptyTitle="No people yet"
        emptyBody="People you mention, and what they want, show up here once you accept them."
        render={(p) => (
          <Card
            accessibilityLabel={`Person: ${p.name}`}
            onPress={() => router.push({ pathname: '/person/[id]', params: { id: p.id } })}
          >
            <CardTitle>{p.name}</CardTitle>
            {p.status === 'suggested' && <Badge label="suggested" />}
          </Card>
        )}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: { gap: 8, marginBottom: 4 },
  row: { flexDirection: 'row', gap: 8, alignItems: 'center' },
  input: { flex: 1, borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
  add: { borderRadius: 10, paddingHorizontal: 16, paddingVertical: 10 },
  disabled: { opacity: 0.5 },
});
