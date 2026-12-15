/**
 * The one Back control on every pushed screen (#624) and on More's screens
 * on phones (#623). It is named "Back" for screen readers (the library's own
 * arrow read "(tabs), back" and linked to the app root), goes to the
 * previous screen when there is one, and otherwise opens its parent: a
 * detail page opened directly (a reload, a pasted link, #380) or a More
 * screen opened from a link.
 */
import { useRouter } from 'expo-router';
import type { ReactElement } from 'react';
import { Pressable, Text } from 'react-native';

import { appHref } from '@/navigation';
import { useTheme } from '@/theme';
import { MIN_TARGET, space, type } from '@/themeTokens';

export function BackButton({ parent }: { parent: string }) {
  const router = useRouter();
  const t = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Back"
      onPress={() => (router.canGoBack() ? router.back() : router.replace(appHref(parent) as never))}
      style={({ pressed }) => [
        {
          minHeight: MIN_TARGET,
          minWidth: MIN_TARGET,
          justifyContent: 'center',
          paddingHorizontal: space.md,
        },
        pressed && { opacity: 0.6 },
      ]}
    >
      <Text style={[type.body, { color: t.primary }]}>‹ Back</Text>
    </Pressable>
  );
}

/** Header options to spread into a pushed screen's `Stack.Screen` options.
 * `parent`: where Back goes with no history, e.g. `/tasks`. */
export function useBackFallback(parent: string): {
  headerLeft: () => ReactElement;
  headerBackVisible: false;
} {
  return { headerLeft: () => <BackButton parent={parent} />, headerBackVisible: false };
}
