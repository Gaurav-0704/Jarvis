import { useEffect, useMemo, useState } from 'react';
import { SectionList, StyleSheet, Text } from 'react-native';

import type { CalendarEvent } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { EmptyState } from '@/components/EmptyState';
import { Screen } from '@/components/Screen';
import { AGENDA_DAYS, groupByDay } from '@/calendar';
import { formatTime } from '@/format';
import { useTheme } from '@/theme';
import { usePullToRefresh } from '@/refresh/usePullToRefresh';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { usePaged } from '@/usePaged';

/** Whether Google granted the assistant's calendar; null until known or if it can't be read. */
function useCalendarGranted(): boolean | null {
  const { call } = useAuth();
  const [granted, setGranted] = useState<boolean | null>(null);
  useEffect(() => {
    let live = true;
    call((api) => api.googleStatus())
      .then((s) => live && setGranted(s.connected && Boolean(s.calendar_enabled)))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [call]);
  return granted;
}

/** The empty agenda's text, following what was granted (#375). */
export function emptyBody(calendarOn: boolean | null): string {
  if (calendarOn === true) return 'Events you approve for the assistant’s calendar appear here.';
  if (calendarOn === false) {
    return 'Calendar access is off. Turn on the assistant’s calendar in Settings, under Gmail, to see its events here.';
  }
  return 'Events you approve for the assistant’s calendar appear here.';
}

/** Calendar tab: the next two weeks as an agenda (#30). */
export default function CalendarScreen() {
  const t = useTheme();
  const list = usePaged<CalendarEvent, never>('agenda', async (api) => {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const end = new Date(start.getTime() + AGENDA_DAYS * 24 * 3600 * 1000);
    return { items: await api.calendarEvents(start, end), next: null };
  });
  const sections = useMemo(() => groupByDay(list.items), [list.items]);
  const pull = usePullToRefresh(list.refresh, list.refreshing);
  useRefreshOnFocus(list.refresh);
  const calendarOn = useCalendarGranted();

  if (!list.loading && sections.length === 0 && !list.error) {
    return (
      <Screen>
        <EmptyState title="Nothing in the next two weeks" body={emptyBody(calendarOn)} />
      </Screen>
    );
  }
  return (
    <Screen>
      {list.error && (
        <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
          {list.error}
        </Text>
      )}
      {pull.indicator}
      <SectionList
        {...pull.props}
        sections={sections}
        keyExtractor={(e) => e.id}
        contentContainerStyle={styles.content}
        renderSectionHeader={({ section }) => (
          <Text accessibilityRole="header" style={[styles.day, { color: t.text }]}>
            {section.title}
          </Text>
        )}
        renderItem={({ item: e }) => (
          <Card accessibilityLabel={`Event: ${e.title}`}>
            <CardTitle>{e.title}</CardTitle>
            <CardMeta>
              {formatTime(e.starts_at)} – {formatTime(e.ends_at)}
              {e.location ? ` · ${e.location}` : ''}
            </CardMeta>
            {e.status !== 'confirmed' && <Badge label={e.status} tone="warn" />}
          </Card>
        )}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { padding: 12, gap: 8 },
  day: { fontSize: 15, fontWeight: '600', marginTop: 8 },
  error: { padding: 8, textAlign: 'center' },
});
