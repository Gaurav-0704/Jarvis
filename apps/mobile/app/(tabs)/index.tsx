import { Thread } from '@/chat/Thread';
import { TodayRow } from '@/chat/TodayRow';
import { Screen } from '@/components/Screen';
import { useAssistantName } from '@/useAssistantName';

/**
 * Chat tab: the main thread with the assistant (#29), and the place to talk
 * to it (Phase 12 slice 4). A question gets its answer here; a request
 * that becomes a task shows its plan, progress and result here too.
 */
export default function ChatScreen() {
  const name = useAssistantName();
  return (
    <Screen>
      <Thread
        threadKey="main"
        load={(api, cursor) => api.chatMessages(cursor)}
        send={(api, body) => api.sendChat(body)}
        emptyTitle={`Chat with ${name}`}
        emptyBody="Ask a question, or give it a task: it shows the plan, works on it here, and brings back the result with its sources. Nothing leaves the system without your approval."
        followTasks
        assistantName={name}
        header={<TodayRow />}
      />
    </Screen>
  );
}
