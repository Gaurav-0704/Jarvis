/**
 * The next steps empty screens offer (Phase 12 F13): one place, so every
 * "nothing here yet" points somewhere useful the same way.
 */
import { useRouter } from 'expo-router';

import { tabHref } from '@/navigation';

import type { EmptyAction } from './EmptyState';

export function useEmptyActions(): {
  askInChat: EmptyAction;
  openConnections: EmptyAction;
} {
  const router = useRouter();
  return {
    askInChat: { label: 'Ask in Chat', onPress: () => router.push(tabHref('chat') as never) },
    openConnections: {
      label: 'Open Connections',
      onPress: () => router.push(tabHref('settings/connections') as never),
    },
  };
}
