import { useEffect, useState } from 'react';
import { Animated, Easing, StyleSheet, View } from 'react-native';

import { railSelectedBackground, useTheme } from '@/theme';
import { motion, radius, space } from '@/themeTokens';
import { useReducedMotion } from '@/useReducedMotion';

/**
 * The phone tab bar's highlight (Phase 12 slice 6, Direction B): a pill
 * behind the open tab that slides to the next one, 250 ms, transform only.
 * Under reduced motion it jumps. Decoration: the tab's selected state is
 * what screen readers hear. ``index`` is the open tab's place in the bar,
 * or null when no bar tab is open (the pill hides).
 */
export function TabPill({ index, count }: { index: number | null; count: number }) {
  const t = useTheme();
  const reduced = useReducedMotion();
  const [width, setWidth] = useState(0);
  const [x] = useState(() => new Animated.Value(0));
  const slot = count > 0 ? width / count : 0;
  useEffect(() => {
    if (index === null || slot === 0) return;
    const to = index * slot;
    if (reduced) {
      x.setValue(to);
      return;
    }
    const slide = Animated.timing(x, {
      toValue: to,
      duration: motion.base,
      easing: Easing.out(Easing.cubic),
      useNativeDriver: true,
    });
    slide.start();
    return () => slide.stop();
  }, [index, slot, reduced, x]);
  return (
    <View
      style={StyleSheet.absoluteFill}
      pointerEvents="none"
      aria-hidden
      importantForAccessibility="no-hide-descendants"
      testID="tab-pill-track"
      onLayout={(e) => setWidth(e.nativeEvent.layout.width)}
    >
      {index !== null && slot > 0 ? (
        <Animated.View
          testID="tab-pill"
          style={[
            styles.pill,
            {
              width: slot - 2 * space.sm,
              backgroundColor: railSelectedBackground(t),
              transform: [{ translateX: x }],
            },
          ]}
        />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  pill: { position: 'absolute', left: space.sm, top: space.xs, height: 52, borderRadius: radius.control },
});
