import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';

/** Placeholder until the tab views land (#30, #31). */
export default function TasksScreen() {
  return (
    <Screen>
      <EmptyState title="No tasks yet" body="Each task gets its own thread. Tasks you start from chat appear here." />
    </Screen>
  );
}
