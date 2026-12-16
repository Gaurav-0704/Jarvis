import { Stack, useLocalSearchParams } from 'expo-router';
import { Text } from 'react-native';

import { useBackFallback } from '@/components/BackFallback';
import { Screen } from '@/components/Screen';
import { usePageTitle } from '@/pageTitle';
import { isSection, SECTIONS, SettingsSection } from '@/settings/SettingsSections';
import { useTheme } from '@/theme';

/** One Settings group (Phase 12 D9), opened from Settings or Today. */
export default function SettingsSectionScreen() {
  const { section } = useLocalSearchParams<{ section: string }>();
  const t = useTheme();
  const back = useBackFallback('/settings');
  const known = isSection(section) ? section : null;
  const title = SECTIONS.find((s) => s.name === known)?.title ?? 'Settings';
  usePageTitle(title);
  return (
    <Screen>
      <Stack.Screen
        options={{
          headerShown: true,
          title,
          ...back,
          headerStyle: { backgroundColor: t.surface },
          headerTintColor: t.text,
        }}
      />
      {known ? (
        <SettingsSection key={known} section={known} />
      ) : (
        <Text accessibilityRole="alert" style={{ color: t.muted, padding: 16 }}>
          There is no such page in Settings.
        </Text>
      )}
    </Screen>
  );
}
