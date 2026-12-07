import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';

/**
 * A row of filter tabs (Suggested / Open / Done …), announced as a named tab
 * list with the current tab selected (#376). Uses the `role` and `aria-*`
 * props: react-native-web ignores the `accessibilityState` object, so the
 * selected state was lost on the web build.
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
            style={[styles.chip, { borderColor: selected ? t.primary : t.border }]}
          >
            <Text style={{ color: selected ? t.primary : t.muted }}>{o.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: 8, alignItems: 'center', flexWrap: 'wrap' },
  chip: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 12, paddingVertical: 4 },
});
