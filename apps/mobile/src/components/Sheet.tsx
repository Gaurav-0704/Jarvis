import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Animated, Easing, Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { useReducedMotion } from '@/useReducedMotion';
import { elevation, MIN_TARGET, motion, radius, space, type } from '@/themeTokens';

/**
 * A sheet over a dimmed screen: detail views, sources, capture. The scrim
 * fades in and the panel slides up (350 ms, transform only); under reduced
 * motion it is simply there (slice 6). Glass (one of the two allowed
 * layers), at least 86 % opaque behind its text. Closing is always one
 * labelled button and the scrim; on Android the back button closes it.
 */
export function Sheet({
  visible,
  title,
  onClose,
  children,
}: {
  visible: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const t = useTheme();
  const reduced = useReducedMotion();
  const [rise] = useState(() => new Animated.Value(1));
  useEffect(() => {
    if (!visible || reduced) {
      rise.setValue(1);
      return;
    }
    rise.setValue(0);
    const up = Animated.timing(rise, {
      toValue: 1,
      duration: motion.slow,
      easing: Easing.out(Easing.cubic),
      useNativeDriver: true,
    });
    up.start();
    return () => up.stop();
  }, [visible, reduced, rise]);
  return (
    <Modal
      visible={visible}
      transparent
      animationType={scrimAnimation(reduced)}
      onRequestClose={onClose}
      accessibilityViewIsModal
    >
      <View style={styles.fill}>
        <Pressable
          style={[StyleSheet.absoluteFill, { backgroundColor: t.scrim }]}
          onPress={onClose}
          accessibilityLabel="Close"
          accessibilityRole="button"
          importantForAccessibility="no"
          aria-hidden
          tabIndex={-1}
        />
        <Animated.View
          testID="sheet-panel"
          style={[
            styles.sheet,
            { backgroundColor: t.glass, borderColor: t.glassRim },
            elevation(2, t),
            {
              transform: [{ translateY: rise.interpolate({ inputRange: [0, 1], outputRange: [SLIDE, 0] }) }],
            },
          ]}
        >
          <View style={styles.header}>
            <Text style={[type.title, styles.title, { color: t.text }]} accessibilityRole="header">
              {title}
            </Text>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Close"
              onPress={onClose}
              style={styles.close}
            >
              <Text style={[type.label, { color: t.primary }]}>Close</Text>
            </Pressable>
          </View>
          <ScrollView contentContainerStyle={styles.content}>{children}</ScrollView>
        </Animated.View>
      </View>
    </Modal>
  );
}

/** The scrim fades; under reduced motion nothing moves. The panel's slide
 * is its own (the Modal's own slide would carry the scrim with it). */
export function scrimAnimation(reduced: boolean): 'fade' | 'none' {
  return reduced ? 'none' : 'fade';
}

/** How far the panel travels as it opens, in points. */
const SLIDE = 80;

const styles = StyleSheet.create({
  fill: { flex: 1, justifyContent: 'flex-end' },
  sheet: {
    maxHeight: '90%',
    width: '100%',
    maxWidth: 720,
    alignSelf: 'center',
    borderTopLeftRadius: radius.card,
    borderTopRightRadius: radius.card,
    borderWidth: 1,
    paddingTop: space.sm,
    // Glass on the web; native keeps the near-solid fill.
    backdropFilter: 'blur(20px)',
  } as object,
  header: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: space.gutter, gap: space.md },
  title: { flex: 1 },
  close: { minHeight: MIN_TARGET, minWidth: MIN_TARGET, alignItems: 'center', justifyContent: 'center' },
  content: { padding: space.gutter, gap: space.md },
});
