import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';

/** Centered message for a screen or list with nothing to show yet. */
export function EmptyState({ title, body }: { title: string; body?: string }) {
  const t = useTheme();
  return (
    <View style={styles.container} accessibilityRole="summary">
      <Text style={[styles.title, { color: t.text }]}>{title}</Text>
      {body ? <Text style={[styles.body, { color: t.muted }]}>{body}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24, gap: 8 },
  title: { fontSize: 18, fontWeight: '600', textAlign: 'center' },
  body: { fontSize: 15, textAlign: 'center', maxWidth: 420 },
});
