import type { ReactNode } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';

/**
 * An inset grouped list (Direction B, like iOS Settings): a heading and
 * its rows on one rounded surface. Rows are `ListRow`s; mark the last one
 * `last` so it draws no divider.
 */
export function Group({ title, footer, children }: { title?: string; footer?: string; children: ReactNode }) {
  const t = useTheme();
  return (
    <View style={styles.group}>
      {title ? (
        <Text accessibilityRole="header" style={[type.caption, styles.title, { color: t.muted }]}>
          {title.toUpperCase()}
        </Text>
      ) : null}
      <View style={[styles.rows, { borderColor: t.border, backgroundColor: t.surface }]}>{children}</View>
      {footer ? <Text style={[type.caption, styles.footer, { color: t.muted }]}>{footer}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  group: { gap: space.xs },
  title: { paddingHorizontal: space.lg, letterSpacing: 0.5 },
  rows: { borderWidth: 1, borderRadius: radius.card, overflow: 'hidden' },
  footer: { paddingHorizontal: space.lg },
});
