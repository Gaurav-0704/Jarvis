/**
 * "Keep me signed in on this device" (ADR 0041), shown on sign-in, setup
 * and link. On: the session survives closing the app, for 7 days at most
 * (absolute). Approvals still need the passkey every time.
 */
import { StyleSheet, Switch, Text, View } from 'react-native';

import { useTheme } from '@/theme';

import { useAuth } from './AuthContext';

export function KeepSignedIn() {
  const t = useTheme();
  const { keepSignedIn, setKeepSignedIn } = useAuth();
  return (
    <View style={styles.box}>
      <View style={styles.row}>
        <Switch
          accessibilityLabel="Keep me signed in on this device"
          value={keepSignedIn}
          onValueChange={setKeepSignedIn}
        />
        <Text style={{ color: t.text }}>Keep me signed in on this device</Text>
      </View>
      <Text style={{ color: t.muted, fontSize: 12 }}>
        For 7 days at most, even after closing the app. Leave it off on a shared computer. Approvals
        still ask for your passkey every time.
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  box: { width: '100%', maxWidth: 360, gap: 4 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8 },
});
