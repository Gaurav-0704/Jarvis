import { useEffect, useState } from 'react';
import { Animated, Easing, StyleSheet } from 'react-native';

import { useTheme } from '@/theme';
import { motion } from '@/themeTokens';
import { useReducedMotion } from '@/useReducedMotion';

/**
 * The assistant's presence: a small accent dot. While a task works it
 * breathes (opacity only, slowly); under reduced motion it stays still.
 * Decoration: screen readers hear the text beside it, not the orb.
 */
export function Orb({ working = false, size = 24 }: { working?: boolean; size?: number }) {
  const t = useTheme();
  const reduced = useReducedMotion();
  const [pulse] = useState(() => new Animated.Value(1));
  useEffect(() => {
    if (!working || reduced) {
      pulse.setValue(1);
      return;
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(pulse, {
          toValue: 0.45,
          duration: motion.slow * 3,
          easing: Easing.inOut(Easing.ease),
          useNativeDriver: true,
        }),
        Animated.timing(pulse, {
          toValue: 1,
          duration: motion.slow * 3,
          easing: Easing.inOut(Easing.ease),
          useNativeDriver: true,
        }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [working, reduced, pulse]);
  return (
    <Animated.View
      aria-hidden
      importantForAccessibility="no-hide-descendants"
      testID={working ? 'orb-working' : 'orb'}
      style={[
        styles.orb,
        {
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: t.primary,
          borderColor: t.accent2,
          opacity: pulse,
        },
      ]}
    />
  );
}

const styles = StyleSheet.create({
  orb: { borderWidth: 2 },
});
