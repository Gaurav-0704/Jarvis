import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function DecisionsScreen() {
  return (
    <Screen>
      <EmptyState title="No decisions logged yet" body="Decisions your assistant makes or you approve are recorded here with their reasons." />
    </Screen>
  );
}
