import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';

import { Button } from './Button';

/** The next step an empty or gone screen offers (Phase 12 F13). */
export interface EmptyAction {
  label: string;
  onPress: () => void;
}

/** Centered message for a screen or list with nothing to show, with the
 * next step when there is one (F13: an empty state says what to do). */
export function EmptyState({ title, body, action }: { title: string; body?: string; action?: EmptyAction }) {
  const t = useTheme();
  return (
    <View style={styles.container} accessibilityRole="summary">
      <Text style={[styles.title, { color: t.text }]}>{title}</Text>
      {body ? <Text style={[styles.body, { color: t.muted }]}>{body}</Text> : null}
      {action ? (
        // Centred: the Button keeps its own size, so it sits in a box of its width.
        <View style={styles.action}>
          <Button label={action.label} tone="secondary" onPress={action.onPress} />
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space.xl, gap: space.sm },
  title: { ...type.headline, textAlign: 'center' },
  body: { ...type.callout, textAlign: 'center', maxWidth: 420 },
  action: { alignSelf: 'center', marginTop: space.xs },
});
