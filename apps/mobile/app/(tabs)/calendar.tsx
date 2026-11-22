import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function CalendarScreen() {
  return (
    <Screen>
      <EmptyState title="No events yet" body="Events your assistant proposes appear here once calendar access is connected." />
    </Screen>
  );
}
