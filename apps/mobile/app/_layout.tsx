import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { ActivityIndicator, View } from 'react-native';

import { AuthProvider, useAuth } from '@/auth/AuthContext';
import { SignInScreen } from '@/auth/SignInScreen';

function Gate() {
  const { state } = useAuth();
  if (state.status === 'loading') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
        <ActivityIndicator accessibilityLabel="Loading" />
      </View>
    );
  }
  if (state.status === 'signedOut') return <SignInScreen />;
  return <Stack screenOptions={{ headerShown: false }} />;
}

/** Root layout: everything behind sign-in. The tab shell arrives in #27. */
export default function RootLayout() {
  return (
    <AuthProvider>
      <Gate />
      <StatusBar style="auto" />
    </AuthProvider>
  );
}
