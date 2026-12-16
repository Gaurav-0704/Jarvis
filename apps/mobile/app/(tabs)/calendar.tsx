import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Platform, SectionList, StyleSheet, Text } from 'react-native';

import type { CalendarEvent } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { EmptyState } from '@/components/EmptyState';
import { useEmptyActions } from '@/components/emptyActions';
import { Screen } from '@/components/Screen';
import { AGENDA_DAYS, groupByDay } from '@/calendar';
import { formatTime } from '@/format';
import { calendarAccess } from '@/google/access';
import type { CalendarAccess } from '@/google/access';
import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';
import { usePullToRefresh } from '@/refresh/usePullToRefresh';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { usePaged } from '@/usePaged';

/**
 * Where the assistant's calendar stands; null until known, or when the status
 * can't be read (then no claim is made). Re-read whenever the tab is opened
 * again, since tabs stay mounted and the switch lives in Settings (#375).
 */
function useCalendarAccess(): { access: CalendarAccess | null; reread: () => Promise<unknown> } {
  const { call } = useAuth();
  const [access, setAccess] = useState<CalendarAccess | null>(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const read = useCallback(
    () =>
      call((api) => api.googleStatus())
        .then((s) => live.current && setAccess(calendarAccess(s)))
        .catch(() => live.current && setAccess(null)),
    [call],
  );
  useEffect(() => {
    void read();
  }, [read]);
  useRefreshOnFocus(read);
  return { access, reread: read };
}

/** The empty agenda's text: what the calendar's state really is, and where
 * the owner can change it on this platform (#375). */
export function emptyBody(access: CalendarAccess | null, web: boolean = Platform.OS === 'web'): string {
  const where = web
    ? 'in Settings › Connections, under Gmail'
    : 'in the web app, under Settings › Connections › Gmail';
  switch (access) {
    case 'granted':
      return 'Events you approve for the assistant’s calendar appear here.';
    case 'off':
      return `Calendar access is off. To see its events here, turn on the assistant’s calendar ${where}.`;
    case 'not_connected':
      return `Google isn’t connected. Connect Gmail ${where}, then turn on the assistant’s calendar.`;
    case 'needs_reconnect':
      return `Google no longer accepts the connection. Disconnect and connect again ${where}.`;
    default:
      return 'Events on the assistant’s calendar appear here.';
  }
}

/** Calendar tab: the next two weeks as an agenda (#30). */
export default function CalendarScreen() {
  const t = useTheme();
  const { openConnections } = useEmptyActions();
  const list = usePaged<CalendarEvent, never>('agenda', async (api) => {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const end = new Date(start.getTime() + AGENDA_DAYS * 24 * 3600 * 1000);
    return { items: await api.calendarEvents(start, end), next: null };
  });
  const sections = useMemo(() => groupByDay(list.items), [list.items]);
  const { access, reread } = useCalendarAccess();
  const { refresh } = list;
  // A pull re-reads the calendar's access too, not only the events (#582).
  const pullBoth = useCallback(async () => {
    await Promise.all([refresh(), reread()]);
  }, [refresh, reread]);
  const pull = usePullToRefresh(pullBoth, list.refreshing);
  useRefreshOnFocus(list.refresh);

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
        // Inside the list, so a pull re-checks an empty agenda too (#582).
        ListEmptyComponent={
          list.loading || list.error ? undefined : (
            <EmptyState
              title="Nothing in the next two weeks"
              body={emptyBody(access)}
              action={access && access !== 'granted' ? openConnections : undefined}
            />
          )
        }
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
  content: { padding: space.md, gap: space.sm, flexGrow: 1 },
  day: { ...type.label, marginTop: space.sm },
  error: { padding: space.sm, textAlign: 'center' },
});
