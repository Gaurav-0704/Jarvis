import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

/** Root layout. Auth gating and the tab shell arrive in #26 and #27. */
export default function RootLayout() {
  return (
    <>
      <Stack screenOptions={{ headerShown: false }} />
      <StatusBar style="auto" />
    </>
  );
}
