import type { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { MIN_TARGET, space, type } from '@/themeTokens';

/**
 * One row of a grouped list (settings, More): a title, an optional line
 * under it and something on the right (a count, a badge, a switch). Solid,
 * never glass (Direction B keeps blur off scrolling lists). Pressable rows
 * are one labelled control, at least 44 pt tall, with a chevron.
 */
export function ListRow({
  title,
  subtitle,
  trailing,
  onPress,
  accessibilityLabel,
  accessibilityHint,
  last,
}: {
  title: string;
  subtitle?: string;
  trailing?: ReactNode;
  onPress?: () => void;
  accessibilityLabel?: string;
  accessibilityHint?: string;
  /** The last row of its group draws no divider. */
  last?: boolean;
}) {
  const t = useTheme();
  const body = (
    <>
      <View style={styles.text}>
        <Text style={[type.body, { color: t.text }]}>{title}</Text>
        {subtitle ? <Text style={[type.caption, { color: t.muted }]}>{subtitle}</Text> : null}
      </View>
      {trailing}
      {onPress ? (
        <Text style={[type.headline, { color: t.muted }]} aria-hidden importantForAccessibility="no">
          ›
        </Text>
      ) : null}
    </>
  );
  const style = [styles.row, { backgroundColor: t.surface }, !last && { borderBottomWidth: 1, borderBottomColor: t.border }];
  if (!onPress) return <View style={style}>{body}</View>;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? (subtitle ? `${title}, ${subtitle}` : title)}
      accessibilityHint={accessibilityHint}
      onPress={onPress}
      style={({ pressed }) => [...style, pressed && { backgroundColor: t.surfaceRaised }]}
    >
      {body}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.md,
    minHeight: MIN_TARGET,
    paddingHorizontal: space.lg,
    paddingVertical: space.md,
  },
  text: { flex: 1, gap: space.xxs },
});
