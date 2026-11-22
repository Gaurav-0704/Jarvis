import type { ReactNode } from 'react';
import { StyleSheet, View } from 'react-native';

import { useTheme } from '@/theme';

/** Themed screen container with a readable max width on wide displays. */
export function Screen({ children }: { children: ReactNode }) {
  const t = useTheme();
  return (
    <View style={[styles.outer, { backgroundColor: t.background }]}>
      <View style={styles.inner}>{children}</View>
    </View>
  );
}

const styles = StyleSheet.create({
  outer: { flex: 1, alignItems: 'center' },
  inner: { flex: 1, width: '100%', maxWidth: 960 },
});
