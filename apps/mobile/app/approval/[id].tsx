import { Stack, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { Text, View } from 'react-native';

import type { Approval } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { useBackFallback } from '@/components/BackFallback';
import { Screen } from '@/components/Screen';
import { usePageTitle } from '@/pageTitle';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

import { LiveApproval } from '../(tabs)/approvals';

/** One approval, the full card (Phase 12 slice 3): the only place with
 * Approve. Opened from the Approvals list. */
export default function ApprovalScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const t = useTheme();
  const back = useBackFallback('/approvals'); // after a reload, Back opens the list
  usePageTitle('Approval'); // generic: no personal data in the browser tab
  const { call } = useAuth();
  const [approval, setApproval] = useState<Approval | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    call((api) => api.approval(id))
      .then((loaded) => active && setApproval(loaded))
      .catch((err: unknown) => active && setError(errorText(err)));
    return () => {
      active = false;
    };
  }, [call, id]);

  return (
    <Screen>
      <Stack.Screen
        options={{
          headerShown: true,
          title: 'Approval',
          ...back,
          headerStyle: { backgroundColor: t.surface },
          headerTintColor: t.text,
        }}
      />
      {error ? (
        <Text accessibilityRole="alert" style={{ color: t.danger, padding: 16 }}>
          {error}
        </Text>
      ) : approval ? (
        <View style={{ flex: 1 }}>
          <LiveApproval key={approval.id} approval={approval} />
        </View>
      ) : (
        <Text style={{ color: t.muted, padding: 16 }}>Loading…</Text>
      )}
    </Screen>
  );
}
