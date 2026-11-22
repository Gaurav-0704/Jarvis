import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function SettingsScreen() {
  return (
    <Screen>
      <EmptyState title="Settings" body="Assistant name, kill switch and devices arrive next." />
    </Screen>
  );
}
