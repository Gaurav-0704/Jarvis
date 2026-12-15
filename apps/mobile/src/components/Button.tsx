import { Pressable, StyleSheet, Text } from 'react-native';

import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';

export type ButtonTone = 'primary' | 'secondary' | 'danger' | 'ghost';

/**
 * A button, at least 44 x 44 pt. `primary` is filled with the accent;
 * `danger` is filled for destructive actions; `secondary` is outlined (Reject
 * and other actions that send nothing); `ghost` is text only, for low-weight
 * actions in a row.
 */
export function Button({
  label,
  onPress,
  disabled,
  tone = 'primary',
  accessibilityHint,
}: {
  label: string;
  onPress: () => void;
  disabled?: boolean;
  tone?: ButtonTone;
  accessibilityHint?: string;
}) {
  const t = useTheme();
  const filled = tone === 'primary' || tone === 'danger';
  const fill = tone === 'danger' ? t.danger : t.primary;
  const textColor = filled ? t.onPrimary : tone === 'ghost' ? t.primary : t.text;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityHint={accessibilityHint}
      accessibilityState={disabled ? { disabled: true } : undefined}
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        filled && { backgroundColor: fill },
        tone === 'secondary' && { borderWidth: 1, borderColor: t.controlBorder, backgroundColor: t.surface },
        pressed && !disabled && styles.pressed,
        disabled && styles.disabled,
      ]}
    >
      <Text style={[type.label, { color: textColor }]}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  button: {
    alignSelf: 'flex-start',
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: MIN_TARGET,
    minWidth: MIN_TARGET,
    borderRadius: radius.control,
    paddingHorizontal: space.gutter,
    paddingVertical: space.sm,
  },
  pressed: { opacity: 0.8 },
  disabled: { opacity: 0.5 },
});
