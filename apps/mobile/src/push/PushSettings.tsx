import { Text } from 'react-native';

import { useTheme } from '@/theme';

/** Placeholder until web push lands (#32). */
export function PushSettings() {
  const t = useTheme();
  return <Text style={{ color: t.muted }}>Push notifications arrive in the next update.</Text>;
}
