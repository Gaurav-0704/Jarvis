import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { ActivityIndicator, Text, View } from 'react-native';

import { AuthProvider, useAuth } from '@/auth/AuthContext';
import { SignInScreen } from '@/auth/SignInScreen';
import { Button } from '@/components/Button';
import { watchForNewVersion } from '@/refresh/appVersion';

function Gate() {
  const { state, refresh } = useAuth();
  if (state.status === 'loading') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
        <ActivityIndicator accessibilityLabel="Loading" />
      </View>
    );
  }
  if (state.status === 'signedOut') return <SignInScreen />;
  if (state.status === 'unreachable') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 }}>
        <Text accessibilityRole="alert">Can&apos;t reach the server. Check your connection.</Text>
        <Button label="Retry" onPress={() => void refresh().catch(() => undefined)} />
      </View>
    );
  }
  return <Stack screenOptions={{ headerShown: false }} />;
}

/** Root layout: everything is behind sign-in; tabs live in app/(tabs). */
export default function RootLayout() {
  // Web: reload when a new deploy is live and the app comes back (#76).
  useEffect(() => watchForNewVersion(), []);
  return (
    <AuthProvider>
      <Gate />
      <StatusBar style="auto" />
    </AuthProvider>
  );
}
