import type { ActivityEntry } from '@/api/client';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { actionLabel, formatDateTime } from '@/format';
import { usePaged } from '@/usePaged';

/** Activity tab: the code-written, hash-chained audit log, read-only (#30). */
export default function ActivityScreen() {
  const list = usePaged<ActivityEntry, number>('activity', async (api, cursor) => {
    const page = await api.activity(cursor);
    return { items: page.items, next: page.next_cursor };
  });
  return (
    <Screen>
      <PagedList
        list={list}
        afterEmailCheck
        keyOf={(e) => String(e.seq)}
        emptyTitle="No activity yet"
        emptyBody="A tamper-evident record of everything the system did, written by code."
        render={(e) => (
          <Card accessibilityLabel={`${actionLabel(e.action)} by ${e.actor}`}>
            <CardTitle>{actionLabel(e.action)}</CardTitle>
            <CardMeta>{e.target}</CardMeta>
            <CardMeta>
              #{e.seq} · {formatDateTime(e.ts)} · {e.actor}
            </CardMeta>
          </Card>
        )}
      />
    </Screen>
  );
}
