import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { useAuth } from '@/auth/AuthContext';
import { CaptureBox } from '@/capture/CaptureBox';
import { TodayRow } from '@/chat/TodayRow';
import { Badge, Card } from '@/components/Card';
import { Group } from '@/components/Group';
import { ListRow } from '@/components/ListRow';
import { Screen } from '@/components/Screen';
import { RiseIn } from '@/motion/RiseIn';
import { formatTime } from '@/format';
import { commitmentsLink, tabHref } from '@/navigation';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { space, tabularNumbers, type } from '@/themeTokens';

import { promiseLine } from '../../app/(tabs)/commitments';
import { countText, guardianState, loadToday, localDay, needsYou } from './today';
import type { TodayData } from './today';

/** At most this many commitments and events on Today; the rest are a tap away. */
export const TODAY_ROWS = 5;

const GUARDIAN_TONE = { calm: 'ok', notice: 'warn', alert: 'danger' } as const;

/**
 * Today (Phase 12 D2): what needs the owner now, in one place (F1).
 * Approvals waiting, commitments due, suggestions waiting on tasks, today's
 * events and the Guardian's state, then the capture field and the daily
 * checklist. Read-only; every row opens the screen that acts on it.
 */
export function TodayScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [data, setData] = useState<TodayData | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(
    () =>
      call((api) => loadToday(api)).then(
        (d) => {
          setData(d);
          setFailed(false);
        },
        () => setFailed(true),
      ),
    [call],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  const go = (path: string) => router.push(tabHref(path) as never);
  const today = localDay(new Date());
  const count = data ? needsYou(data) : null;

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.page}>
        <RiseIn index={0}>
          <Card level={2}>
            <Text
              accessibilityRole="header"
              aria-level={1}
              style={[type.title, tabularNumbers, { color: t.text }]}
            >
              {count === null
                ? failed
                  ? 'Couldn\u2019t load today'
                  : 'Checking what needs you\u2026'
                : count.count === 0
                  ? 'Nothing needs you right now'
                  : count.count === 1 && !count.more
                    ? '1 thing needs you'
                    : `${countText(count)} things need you`}
            </Text>
            <Text style={[type.callout, { color: t.muted }]}>
              {failed && !data
                ? 'It tries again when you come back to this screen.'
                : 'Approvals, promises due, suggestions and the Guardian, in one place.'}
            </Text>
          </Card>
        </RiseIn>

        <RiseIn index={1}>
          <Group title="Needs you">
            <ListRow
              title="Approvals waiting"
              subtitle={data?.approvals === null ? 'Couldn\u2019t load' : undefined}
              // The count is in the label too: VoiceOver reads it (#633 review).
              accessibilityLabel={labelled(
                'Approvals waiting',
                data?.approvals === null ? null : data?.approvals,
              )}
              trailing={<Count n={data?.approvals ?? null} />}
              onPress={() => go('approvals')}
            />
            <ListRow
              title="Suggestions to review"
              subtitle={
                data?.suggested === null
                  ? 'Couldn\u2019t load'
                  : data?.suggested && data.suggested.tasks.length > 0
                    ? `From ${data.suggested.tasks.length} task${data.suggested.tasks.length === 1 ? '' : 's'}`
                    : undefined
              }
              accessibilityLabel={labelled(
                'Suggestions to review',
                data?.suggested ? countText(data.suggested) : data?.suggested === null ? null : undefined,
              )}
              trailing={<Count n={data?.suggested ? countText(data.suggested) : null} />}
              onPress={() => {
                const only = data?.suggested?.tasks.length === 1 ? data.suggested.tasks[0] : undefined;
                if (only) router.push({ pathname: '/task/[id]', params: { id: only, focus: 'suggestions' } });
                else router.push(commitmentsLink('suggested'));
              }}
            />
            {(data?.due?.items ?? []).slice(0, TODAY_ROWS).map((c, i, all) => (
              <ListRow
                key={c.id}
                title={`${promiseLine(c)}: ${c.what}`}
                subtitle={c.due! < today ? `Overdue since ${c.due}` : 'Due today'}
                trailing={c.due! < today ? <Badge label="Overdue" tone="warn" /> : undefined}
                // Open promises, where this one is (#633 review: not Suggested).
                onPress={() => router.push(commitmentsLink('open'))}
                last={i === all.length - 1 && data!.due!.count <= TODAY_ROWS}
              />
            ))}
            {data?.due && data.due.count > TODAY_ROWS ? (
              <ListRow
                title={`All ${countText(data.due)} promises due`}
                onPress={() => router.push(commitmentsLink('open'))}
                last
              />
            ) : null}
            {data?.due && data.due.count === 0 ? <ListRow title="No promises due today" last /> : null}
            {data && data.due === null ? <ListRow title={'Couldn\u2019t load promises due'} last /> : null}
          </Group>
        </RiseIn>

        <RiseIn index={2}>
          <Group title="Today">
            {data?.events === null ? <ListRow title={'Couldn\u2019t load the calendar'} last /> : null}
            {data?.events && data.events.length === 0 ? (
              <ListRow title="No events today" onPress={() => go('calendar')} last />
            ) : null}
            {(data?.events ?? []).slice(0, TODAY_ROWS).map((e, i, all) => (
              <ListRow
                key={e.id}
                title={e.title}
                subtitle={[
                  `${formatTime(e.starts_at)}\u2013${formatTime(e.ends_at)}`,
                  e.location,
                  e.status === 'proposed' ? 'Proposed' : null,
                ]
                  .filter(Boolean)
                  .join(' \u00b7 ')}
                onPress={() => go('calendar')}
                last={i === all.length - 1}
              />
            ))}
          </Group>
        </RiseIn>

        <RiseIn index={3}>
          <Group title="Guardian">
            {data?.guardian ? (
              <ListRow
                title={guardianState(data.guardian).text}
                subtitle="Security & control: kill switch, stop outbound, devices"
                trailing={
                  <Badge
                    label={
                      guardianState(data.guardian).level === 'calm'
                        ? 'Calm'
                        : guardianState(data.guardian).level === 'notice'
                          ? 'Notice'
                          : 'Alert'
                    }
                    tone={GUARDIAN_TONE[guardianState(data.guardian).level]}
                  />
                }
                onPress={() => go('settings/security')}
                last
              />
            ) : (
              <ListRow
                title={data || failed ? 'Couldn\u2019t load the Guardian\u2019s report' : 'Checking\u2026'}
                subtitle="Security & control: kill switch, stop outbound, devices"
                onPress={() => go('settings/security')}
                last
              />
            )}
          </Group>
        </RiseIn>

        <View style={styles.capture}>
          <CaptureBox onTask={() => undefined} />
        </View>
        <TodayRow />
      </ScrollView>
    </Screen>
  );
}

/** A row's spoken label with its count: "Approvals waiting, 2". */
function labelled(title: string, n: number | string | null | undefined): string {
  if (n === null) return `${title}, couldn\u2019t load`;
  return n === undefined ? title : `${title}, ${n}`;
}

/** A count for a row: a number, or nothing while it loads or can't. */
function Count({ n }: { n: number | string | null }) {
  const t = useTheme();
  if (n === null) return null;
  const zero = n === 0 || n === '0';
  return <Text style={[type.headline, tabularNumbers, { color: zero ? t.muted : t.text }]}>{n}</Text>;
}

const styles = StyleSheet.create({
  page: { padding: space.lg, gap: space.xl },
  capture: { gap: space.sm },
});
