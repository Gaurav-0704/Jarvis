import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Animated, Easing } from 'react-native';
import type { StyleProp, ViewStyle } from 'react-native';

import { motion } from '@/themeTokens';
import { useReducedMotion } from '@/useReducedMotion';

/** How far a card rises, in points. */
export const RISE = 12;
/** Cards after this one don't wait longer: a long list doesn't trickle in. */
export const MAX_STAGGER = 8;

/** The delay before card ``index`` rises (Direction B: 30 ms apart). */
export function riseDelay(index: number): number {
  return Math.min(Math.max(index, 0), MAX_STAGGER) * motion.stagger;
}

/**
 * A card rising in on load (Phase 12 slice 6, Direction B): opacity and a
 * short upward slide, 250 ms, staggered 30 ms by position. Transform and
 * opacity only. Under reduced motion it's simply there.
 */
export function RiseIn({
  index = 0,
  style,
  children,
}: {
  index?: number;
  style?: StyleProp<ViewStyle>;
  children: ReactNode;
}) {
  const reduced = useReducedMotion();
  const [shown] = useState(() => new Animated.Value(reduced ? 1 : 0));
  useEffect(() => {
    if (reduced) {
      shown.setValue(1);
      return;
    }
    const rise = Animated.timing(shown, {
      toValue: 1,
      duration: motion.base,
      delay: riseDelay(index),
      easing: Easing.out(Easing.cubic),
      useNativeDriver: true,
    });
    rise.start();
    return () => rise.stop();
  }, [reduced, shown, index]);
  return (
    <Animated.View
      testID="rise-in"
      style={[
        style,
        {
          opacity: shown,
          transform: [{ translateY: shown.interpolate({ inputRange: [0, 1], outputRange: [RISE, 0] }) }],
        },
      ]}
    >
      {children}
    </Animated.View>
  );
}
