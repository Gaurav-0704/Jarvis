import { Platform, Pressable, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';

/**
 * A row of filter tabs (Suggested / Open / Done …), announced as a named tab
 * list with the current tab selected (#376). Uses the `role` and `aria-*`
 * props: react-native-web ignores the `accessibilityState` object, so the
 * selected state was lost on the web build.
 *
 * On the web, Space selects a tab as Enter does: react-native-web only lets
 * Space press elements with the "button" role, and a tab is expected to
 * respond to both keys.
 */
export function SegmentTabs<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  /** What the tabs choose, e.g. "Show tasks". */
  label: string;
  options: readonly { label: string; value: T }[];
  value: T;
  onChange: (value: T) => void;
}) {
  const t = useTheme();
  return (
    <View style={styles.row} role="tablist" aria-label={label}>
      {options.map((o) => {
        const selected = value === o.value;
        return (
          <Pressable
            key={o.value}
            role="tab"
            aria-label={o.label}
            aria-selected={selected}
            onPress={() => onChange(o.value)}
            {...spaceSelects(() => onChange(o.value))}
            style={[
              styles.chip,
              selected
                ? { borderColor: t.primary, backgroundColor: t.primarySoft }
                : { borderColor: t.controlBorder, backgroundColor: t.surface },
            ]}
          >
            <Text style={[type.label, { color: selected ? t.primary : t.muted }]}>{o.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

type KeyEvent = { key: string; preventDefault: () => void };

/** Web only: Space selects the tab (react-native-web's Pressable takes onKeyDown). */
function spaceSelects(select: () => void): object {
  if (Platform.OS !== 'web') return {};
  return {
    onKeyDown: (e: KeyEvent) => {
      if (e.key === ' ' || e.key === 'Spacebar') {
        e.preventDefault();
        select();
      }
    },
  };
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: space.sm, alignItems: 'center', flexWrap: 'wrap' },
  chip: {
    minHeight: MIN_TARGET,
    minWidth: MIN_TARGET,
    justifyContent: 'center',
    alignItems: 'center',
    borderWidth: 1,
    borderRadius: radius.pill,
    paddingHorizontal: space.lg,
  },
});
