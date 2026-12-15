import type { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import type { Theme } from '@/theme';
import { elevation, MIN_TARGET, radius, space, type } from '@/themeTokens';

/** Card levels: 0 flat on the page, 1 a solid list surface (default), 2 raised. */
export type CardLevel = 0 | 1 | 2;

/** A surface. Pressable (one labelled control, 44 pt tall at least) when `onPress` is given. */
export function Card({
  children,
  onPress,
  accessibilityLabel,
  accessibilityHint,
  expanded,
  level = 1,
}: {
  children: ReactNode;
  onPress?: () => void;
  accessibilityLabel?: string;
  accessibilityHint?: string;
  /** For a card that shows more when pressed: whether it does now. */
  expanded?: boolean;
  level?: CardLevel;
}) {
  const t = useTheme();
  const style = [styles.card, levelStyle(level, t)];
  if (onPress) {
    return (
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel}
        accessibilityHint={accessibilityHint}
        accessibilityState={expanded === undefined ? undefined : { expanded }}
        onPress={onPress}
        style={({ pressed }) => [...style, styles.pressable, pressed && styles.pressed]}
      >
        {children}
      </Pressable>
    );
  }
  // Static cards don't group their content: screen readers must still reach
  // any controls inside (a grouped label would hide them).
  return <View style={style}>{children}</View>;
}

function levelStyle(level: CardLevel, t: Theme) {
  if (level === 0) return { backgroundColor: t.background, borderColor: t.border };
  if (level === 2) return { backgroundColor: t.surfaceRaised, borderColor: t.border, ...elevation(2, t) };
  return { backgroundColor: t.surface, borderColor: t.border, ...elevation(1, t) };
}

/** Primary and secondary text lines for cards. */
export function CardTitle({ children }: { children: ReactNode }) {
  const t = useTheme();
  return <Text style={[type.headline, { color: t.text }]}>{children}</Text>;
}

export function CardMeta({ children }: { children: ReactNode }) {
  const t = useTheme();
  return <Text style={[type.caption, { color: t.muted }]}>{children}</Text>;
}

export type BadgeTone = 'neutral' | 'accent' | 'warn' | 'danger' | 'ok';

/**
 * A small labelled pill, e.g. a status or risk level. The label is the
 * meaning; the colour only repeats it (never colour alone).
 */
export function Badge({ label, tone = 'neutral' }: { label: string; tone?: BadgeTone }) {
  const t = useTheme();
  const colors = badgeColors(t)[tone];
  return (
    <Text style={[styles.badge, type.micro, { color: colors.fg, backgroundColor: colors.bg, borderColor: colors.fg }]}>
      {label}
    </Text>
  );
}

/** Text and fill of each badge tone (the contrast test checks every pair). */
export function badgeColors(t: Theme): Record<BadgeTone, { fg: string; bg: string }> {
  return {
    neutral: { fg: t.muted, bg: t.surface },
    accent: { fg: t.primary, bg: t.primarySoft },
    ok: { fg: t.ok, bg: t.okSoft },
    warn: { fg: t.warn, bg: t.warnSoft },
    danger: { fg: t.danger, bg: t.dangerSoft },
  };
}

const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: radius.card, padding: space.lg, gap: space.xs },
  pressable: { minHeight: MIN_TARGET },
  pressed: { opacity: 0.85 },
  badge: {
    alignSelf: 'flex-start',
    borderWidth: 1,
    borderRadius: radius.pill,
    paddingHorizontal: space.sm,
    paddingVertical: space.xxs,
    overflow: 'hidden',
  },
});
