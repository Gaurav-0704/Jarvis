import { Thread } from '@/chat/Thread';
import { Screen } from '@/components/Screen';
import { useAssistantName } from '@/useAssistantName';

/** Chat tab: the main thread with the assistant (#29). */
export default function ChatScreen() {
  const name = useAssistantName();
  return (
    <Screen>
      <Thread
        threadKey="main"
        load={(api, cursor) => api.chatMessages(cursor)}
        send={(api, body) => api.sendChat(body)}
        emptyTitle={`Chat with ${name}`}
        emptyBody="Ask for anything. Nothing leaves the system without your approval."
      />
    </Screen>
  );
}
