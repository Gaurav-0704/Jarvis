import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useAuth } from '@/auth/AuthContext';
import { FALLBACK_ASSISTANT_NAME } from '@/config';

/** Signed-in home. Replaced by the tab shell in #27. */
export default function Index() {
  const { state, signOut } = useAuth();
  const name = state.status === 'signedIn' ? state.me.assistant_name : FALLBACK_ASSISTANT_NAME;
  const who = state.status === 'signedIn' ? state.me.display_name : '';
  return (
    <View style={styles.container}>
      <Text style={styles.title} accessibilityRole="header">
        {name}
      </Text>
      <Text>Signed in as {who}.</Text>
      <Pressable accessibilityRole="button" onPress={() => void signOut()}>
        <Text style={styles.link}>Sign out</Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 8 },
  title: { fontSize: 24, fontWeight: '600' },
  link: { color: '#2f5cd6', textDecorationLine: 'underline' },
});
