import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';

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
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space.xl, gap: space.sm },
  title: { ...type.headline, textAlign: 'center' },
  body: { ...type.callout, textAlign: 'center', maxWidth: 420 },
});
