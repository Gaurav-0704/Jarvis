import type { Approval } from '@/api/client';
import { ApprovalCard } from '@/approvals/ApprovalCard';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { usePaged } from '@/usePaged';

/** Approvals tab: what would happen, to what, and how risky (#30). */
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
        render={(a) => <ApprovalCard approval={a} />}
      />
    </Screen>
  );
}
