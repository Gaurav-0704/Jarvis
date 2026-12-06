import { Text, View } from 'react-native';

import { useTheme } from '@/theme';

import { onPhone } from './device';
import { lastContact, lastSeenText, useReachable } from './status';

/** On a phone the server is reached over Tailscale (ADR 0030): when it's
 * off, nothing gets through, so say that first (#270). */
export const TAILSCALE_HINT = "Can't reach your server. Is Tailscale on?";

/** The sentence shown when the core can't be reached (#145). */
export function offlineMessage(
  assistantName: string,
  last: Date | null,
  now?: Date,
  phone: boolean = onPhone(),
): string {
  const seen = lastSeenText(last, now);
  return [
    phone ? TAILSCALE_HINT : null,
    phone
      ? `Or the laptop ${assistantName} runs on may be asleep or off.`
      : `${assistantName} is offline: the laptop it runs on may be asleep or off.`,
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
