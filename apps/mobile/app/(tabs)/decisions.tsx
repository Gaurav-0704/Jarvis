import type { Decision } from '@/api/client';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { useEmptyActions } from '@/components/emptyActions';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { formatDateTime } from '@/format';
import { usePaged } from '@/usePaged';

/** Decision Log tab: decisions with their reasoning and source (#30). */
export default function DecisionsScreen() {
  const { askInChat } = useEmptyActions();
  const list = usePaged<Decision, string>('decisions', async (api, cursor) => {
    const page = await api.decisions(cursor);
    return { items: page.items, next: page.next_cursor };
  });
  return (
    <Screen>
      <PagedList
        riseIn
        list={list}
        keyOf={(d) => d.id}
        emptyTitle="No decisions logged yet"
        emptyAction={askInChat}
        emptyBody="Decisions your assistant makes or you approve are recorded here with their reasons."
        render={(d) => (
          <Card accessibilityLabel={`Decision: ${d.title}`}>
            <CardTitle>{d.title}</CardTitle>
            <CardMeta>{d.reasoning}</CardMeta>
            <CardMeta>
              {formatDateTime(d.created_at)}
              {d.source_ref ? ` · source: ${d.source_ref}` : ''}
            </CardMeta>
          </Card>
        )}
      />
    </Screen>
  );
}
