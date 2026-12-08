/**
 * A back button for detail pages opened directly (a reload, a pasted link):
 * with nothing to go back to, the header had no back arrow and no way to the
 * app (#380). Then the header gets "Back", which opens the parent tab.
 * With history, the navigator's own back arrow is kept.
 */
import { useRouter } from 'expo-router';
import type { ReactElement } from 'react';
import { Pressable, Text } from 'react-native';

import { appHref } from '@/navigation';
import { useTheme } from '@/theme';

/** Header options to spread into a detail page's `Stack.Screen` options.
 * `parent`: the tab's path, e.g. `/tasks`. */
export function useBackFallback(parent: string): { headerLeft?: () => ReactElement } {
  const router = useRouter();
  const t = useTheme();
  if (router.canGoBack()) return {};
  return {
    headerLeft: () => (
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Back"
        hitSlop={8}
        onPress={() => router.replace(appHref(parent) as never)}
        style={{ paddingHorizontal: 12 }}
      >
        <Text style={{ color: t.text, fontSize: 16 }}>‹ Back</Text>
      </Pressable>
    ),
  };
}
