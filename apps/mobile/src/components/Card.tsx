import type { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';

/** A bordered surface. Pressable (one labelled control) when `onPress` is given. */
export function Card({
  children,
  onPress,
  accessibilityLabel,
  accessibilityHint,
  expanded,
}: {
  children: ReactNode;
  onPress?: () => void;
  accessibilityLabel?: string;
  accessibilityHint?: string;
  /** For a card that shows more when pressed: whether it does now. */
  expanded?: boolean;
}) {
  const t = useTheme();
  const style = [styles.card, { backgroundColor: t.surface, borderColor: t.border }];
  if (onPress) {
    return (
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel}
        accessibilityHint={accessibilityHint}
        accessibilityState={expanded === undefined ? undefined : { expanded }}
        onPress={onPress}
        style={style}
      >
        {children}
      </Pressable>
    );
  }
  // Static cards don't group their content: screen readers must still reach
  // any controls inside (a grouped label would hide them).
  return <View style={style}>{children}</View>;
}

/** Primary and secondary text lines for cards. */
export function CardTitle({ children }: { children: ReactNode }) {
  const t = useTheme();
  return <Text style={[styles.title, { color: t.text }]}>{children}</Text>;
}

export function CardMeta({ children }: { children: ReactNode }) {
  const t = useTheme();
  return <Text style={[styles.meta, { color: t.muted }]}>{children}</Text>;
}

/** A small labelled pill, e.g. a status or risk level. */
export function Badge({ label, tone = 'neutral' }: { label: string; tone?: 'neutral' | 'warn' | 'danger' | 'ok' }) {
  const t = useTheme();
  const colors = {
    neutral: t.muted,
    ok: t.dark ? '#7dd3a0' : '#1e7a46',
    warn: t.dark ? '#f5c46b' : '#8a5a00',
    danger: t.danger,
  } as const;
  return (
    <Text style={[styles.badge, { color: colors[tone], borderColor: colors[tone] }]}>{label}</Text>
  );
}

const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: 12, padding: 12, gap: 4 },
  title: { fontSize: 16, fontWeight: '600' },
  meta: { fontSize: 13 },
  badge: {
    alignSelf: 'flex-start',
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 8,
    paddingVertical: 2,
    fontSize: 12,
    overflow: 'hidden',
  },
});
