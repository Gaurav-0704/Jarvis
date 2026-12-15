import type { ReactNode } from 'react';
import { Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';
import { useReducedMotion } from '@/useReducedMotion';
import { elevation, MIN_TARGET, radius, space, type } from '@/themeTokens';

/**
 * A sheet over a dimmed screen: detail views, sources, capture. It slides
 * up, or fades in under reduced motion. Glass (one of the two allowed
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
  return (
    <Modal
      visible={visible}
      transparent
      animationType={reduced ? 'fade' : 'slide'}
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
        <View
          role="dialog"
          aria-modal
          aria-label={title}
          style={[styles.sheet, { backgroundColor: t.glass, borderColor: t.glassRim }, elevation(2, t)]}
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
        </View>
      </View>
    </Modal>
  );
}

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
