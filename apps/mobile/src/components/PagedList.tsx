import type { ReactElement } from 'react';
import { ActivityIndicator, FlatList, StyleSheet, Text, View } from 'react-native';

import { usePullToRefresh } from '@/refresh/usePullToRefresh';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import type { Paged } from '@/usePaged';

import { RiseIn } from '@/motion/RiseIn';

import { EmptyState } from './EmptyState';
import type { EmptyAction } from './EmptyState';

export interface PagedListProps<T> {
  list: Paged<T>;
  keyOf(item: T): string;
  render(item: T): ReactElement;
  emptyTitle: string;
  emptyBody?: string;
  /** The next step from the empty list (F13). */
  emptyAction?: EmptyAction;
  header?: ReactElement;
  /** Reload when an email check finishes (#371): only lists showing what a check writes. */
  afterEmailCheck?: boolean;
  /**
   * Let the cards rise in on load (slice 6). Off by default: only for rows
   * that open or show something. A row with an action (approve, reject,
   * accept, discard, file) must not move under a finger or take a tap while
   * still faint (#648 review).
   */
  riseIn?: boolean;
}

/**
 * A refreshable, infinitely scrolling list with loading, empty and error
 * states. Pull to refresh (on the web too), and it reloads when its screen is
 * opened again or the app comes back (#76).
 */
export function PagedList<T>({
  list,
  keyOf,
  render,
  emptyTitle,
  emptyBody,
  emptyAction,
  header,
  afterEmailCheck = false,
  riseIn = false,
}: PagedListProps<T>) {
  const t = useTheme();
  const pull = usePullToRefresh(list.refresh, list.refreshing);
  useRefreshOnFocus(list.refresh, { afterEmailCheck });
  if (list.loading) {
    return <ActivityIndicator style={styles.flex} accessibilityLabel="Loading" />;
  }
  return (
    <View style={styles.flex}>
      {pull.indicator}
      <FlatList
        {...pull.props}
        data={list.items}
        keyExtractor={keyOf}
        // Cards rise in, 30 ms apart (slice 6), only where asked: see `riseIn`.
        renderItem={({ item, index }) =>
          riseIn ? <RiseIn index={index}>{render(item)}</RiseIn> : render(item)
        }
        contentContainerStyle={[styles.content, list.items.length === 0 && styles.flex]}
        onEndReached={() => void list.loadMore()}
        onEndReachedThreshold={0.4}
        ListHeaderComponent={
          <>
            {header}
            {list.error ? (
              <Text accessibilityRole="alert" style={[styles.error, { color: t.danger }]}>
                {list.error}
              </Text>
            ) : null}
          </>
        }
        ListEmptyComponent={
          list.error ? undefined : <EmptyState title={emptyTitle} body={emptyBody} action={emptyAction} />
        }
      />
    </View>
  );
}

const styles = StyleSheet.create({
  flex: { flexGrow: 1 },
  content: { padding: 12, gap: 8 },
  error: { padding: 8, textAlign: 'center' },
});
