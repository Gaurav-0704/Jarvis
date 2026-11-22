import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function ApprovalsScreen() {
  return (
    <Screen>
      <EmptyState title="Nothing waiting for approval" body="Anything that leaves the system (an email draft, a calendar event) waits here for your yes." />
    </Screen>
  );
}
