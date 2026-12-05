import { Text, View } from 'react-native';

import { useTheme } from '@/theme';

import { lastContact, lastSeenText, useReachable } from './status';

/** The sentence shown when the core can't be reached (#145). */
export function offlineMessage(assistantName: string, last: Date | null, now?: Date): string {
  const seen = lastSeenText(last, now);
  return [
    `${assistantName} is offline: the laptop it runs on may be asleep or off.`,
    seen ? `${seen}.` : null,
    'Nothing is lost; it catches up when the laptop is back.',
  ]
    .filter(Boolean)
    .join(' ');
}

/** A strip over the app while requests can't reach the core. */
export function OfflineBanner({ assistantName }: { assistantName: string }) {
  const reachable = useReachable();
  const t = useTheme();
  if (reachable) return null;
  return (
    <View
      style={{ padding: 8, backgroundColor: t.surface, borderBottomWidth: 1, borderColor: t.border }}
    >
      <Text accessibilityRole="alert" style={{ color: t.text }}>
        {offlineMessage(assistantName, lastContact())}
      </Text>
    </View>
  );
}
