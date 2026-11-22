import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function ActivityScreen() {
  return (
    <Screen>
      <EmptyState title="No activity yet" body="A tamper-evident record of everything the system did, written by code." />
    </Screen>
  );
}
