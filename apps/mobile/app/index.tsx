import { StyleSheet, Text, View } from 'react-native';

import { FALLBACK_ASSISTANT_NAME } from '@/config';

/** Placeholder start screen until sign-in (#26) lands. */
export default function Index() {
  return (
    <View style={styles.container} accessibilityRole="summary">
      <Text style={styles.title} accessibilityRole="header">
        {FALLBACK_ASSISTANT_NAME}
      </Text>
      <Text>Sign-in is coming next.</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 8 },
  title: { fontSize: 24, fontWeight: '600' },
});
