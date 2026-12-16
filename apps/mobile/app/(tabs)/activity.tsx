import { useState } from 'react';

import { actorName } from '@/activity/actorName';
import type { ActivityEntry } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { actionLabel, formatDateTime } from '@/format';
import { usePaged } from '@/usePaged';

/** Activity tab: the code-written, hash-chained audit log, read-only (#30). */
export default function ActivityScreen() {
  const { state } = useAuth();
  const me = state.status === 'signedIn' ? state.me : null;
  const list = usePaged<ActivityEntry, number>('activity', async (api, cursor) => {
    const page = await api.activity(cursor);
    return { items: page.items, next: page.next_cursor };
  });
  return (
    <Screen>
      <PagedList
        riseIn
        list={list}
        afterEmailCheck
        keyOf={(e) => String(e.seq)}
        emptyTitle="No activity yet"
        emptyBody="A tamper-evident record of everything the system did, written by code."
        render={(e) => <Entry entry={e} who={me ? actorName(e.actor, me) : e.actor} />}
      />
    </Screen>
  );
}

/** One entry: who did it by name; tapping shows the actor id the log holds (#374). */
function Entry({ entry: e, who }: { entry: ActivityEntry; who: string }) {
  const [showId, setShowId] = useState(false);
  return (
    <Card
      accessibilityLabel={`${actionLabel(e.action)} by ${who}${showId ? `, id ${e.actor}` : ''}`}
      accessibilityHint="Shows the actor id the log holds"
      expanded={showId}
      onPress={() => setShowId((v) => !v)}
    >
      <CardTitle>{actionLabel(e.action)}</CardTitle>
      <CardMeta>{e.target}</CardMeta>
      <CardMeta>
        #{e.seq} · {formatDateTime(e.ts)} · {who}
      </CardMeta>
      {showId ? <CardMeta>Actor id: {e.actor}</CardMeta> : null}
    </Card>
  );
}
