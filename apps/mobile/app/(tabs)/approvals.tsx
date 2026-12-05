import { useState } from 'react';
import { Text } from 'react-native';

import { ApiError } from '@/api/client';
import type { Approval } from '@/api/client';
import { ApprovalCard } from '@/approvals/ApprovalCard';
import { useAuth } from '@/auth/AuthContext';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { usePaged } from '@/usePaged';

function messageFor(err: unknown): string {
  if (err instanceof Error && err.name === 'NotAllowedError') return 'The passkey prompt was cancelled.';
  if (err instanceof Error && err.message.startsWith('This request changed')) return err.message;
  if (err instanceof ApiError) {
    if (err.detail === 'expired') return 'This approval expired.';
    if (err.detail === 'not_pending') return 'This was already decided.';
    return `The server returned an error (${err.status}).`;
  }
  return 'Something went wrong.';
}

/** One approval with its own Approve (passkey) and Reject actions. */
export function LiveApproval({ approval }: { approval: Approval }) {
  const t = useTheme();
  const { call, approve } = useAuth();
  const [current, setCurrent] = useState(approval);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function act(run: () => Promise<Approval>) {
    setBusy(true);
    setError(null);
    try {
      setCurrent(await run());
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <ApprovalCard
        approval={current}
        busy={busy}
        onApprove={() => void act(() => approve(current.id, current.payload))}
        onReject={() => void act(() => call((api) => api.rejectApproval(current.id)))}
      />
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
    </>
  );
}

/** Approvals tab: what would happen, to what, and how risky (#30, ADR 0022). */
export default function ApprovalsScreen() {
  const list = usePaged<Approval, string>('approvals', async (api, cursor) => {
    const page = await api.approvals({ cursor });
    return { items: page.items, next: page.next_cursor };
  });
  return (
    <Screen>
      <PagedList
        list={list}
        keyOf={(a) => a.id}
        emptyTitle="Nothing waiting for approval"
        emptyBody="Anything that leaves the system (an email draft, a calendar event) waits here for your yes."
        render={(a) => <LiveApproval approval={a} />}
      />
    </Screen>
  );
}
