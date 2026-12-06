import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { ActivityIndicator, View } from 'react-native';

import { AuthProvider, useAuth } from '@/auth/AuthContext';
import { HandoffPage, isHandoffPath } from '@/auth/HandoffPage';
import { SignInScreen } from '@/auth/SignInScreen';
import { CLOCK_MESSAGE } from '@/api/client';
import { Button } from '@/components/Button';
import { ThemedText as Text } from '@/components/ThemedText';
import { FALLBACK_ASSISTANT_NAME } from '@/config';
import { EmailCheckBanner, useEmailCheckOnOpen } from '@/google/emailCheck';
import { OfflineBanner, offlineMessage } from '@/offline/OfflineBanner';
import { registerShell } from '@/offline/registerShell';
import { lastContact } from '@/offline/status';
import { usePushRenewal } from '@/push/usePushRenewal';
import { watchForNewVersion } from '@/refresh/appVersion';

/** A link code (#45) in the address bar, if a signed-in browser opened a
 * link QR code: the sign-in screen never reads it, so drop it here. */
function useDropLinkCodeWhenSignedIn(signedIn: boolean) {
  useEffect(() => {
    if (!signedIn || typeof window === 'undefined' || !window.location?.hash.startsWith('#link=')) return;
    window.history?.replaceState?.(null, '', window.location.pathname + window.location.search);
  }, [signedIn]);
}

function Gate() {
  const { state, refresh, call } = useAuth();
  useDropLinkCodeWhenSignedIn(state.status === 'signedIn');
  // Web: keep this device's notifications working (renewal).
  usePushRenewal(call, state.status === 'signedIn' ? state.me.user_id : null);
  // Check email now when the app opens or comes back (#349).
  const checkingEmail = useEmailCheckOnOpen(call, state.status === 'signedIn' ? state.me.user_id : null);
  if (state.status === 'loading') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
        <ActivityIndicator accessibilityLabel="Loading" />
      </View>
    );
  }
  if (state.status === 'signedOut') return <SignInScreen />;
  if (state.status === 'clockWrong') {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 }}>
        <Text accessibilityRole="alert">{CLOCK_MESSAGE}</Text>
        <Button label="Retry" onPress={() => void refresh().catch(() => undefined)} />
      </View>
    );
  }
  if (state.status === 'unreachable') {
    // The core runs on the owner's laptop, which may be asleep (#145).
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 }}>
        <Text accessibilityRole="alert">{offlineMessage(FALLBACK_ASSISTANT_NAME, lastContact())}</Text>
        <Button label="Retry" onPress={() => void refresh().catch(() => undefined)} />
      </View>
    );
  }
  return (
    <View style={{ flex: 1 }}>
      <OfflineBanner assistantName={state.me.assistant_name} />
      <EmailCheckBanner checking={checkingEmail} />
      <Stack screenOptions={{ headerShown: false }} />
    </View>
  );
}

/** Root layout: everything is behind sign-in; tabs live in app/(tabs). */
export default function RootLayout() {
  // Web: reload when a new deploy is live and the app comes back (#76).
  useEffect(() => watchForNewVersion(), []);
  // Web: cache the app shell so it opens while the laptop is away (#145).
  useEffect(() => void registerShell(), []);
  // The page a native app opens in the browser sheet (#263): no session, no
  // sign-in screen; only the one-time hand-off from the URL fragment.
  if (isHandoffPath()) return <HandoffPage />;
  return (
    <AuthProvider>
      <Gate />
      <StatusBar style="auto" />
    </AuthProvider>
  );
}
