import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';
import { useAssistantName } from '@/useAssistantName';

/** Chat tab placeholder until #29. */
export default function ChatScreen() {
  const name = useAssistantName();
  return (
    <Screen>
      <EmptyState title={`Chat with ${name}`} body="Messages arrive in the next update." />
    </Screen>
  );
}
