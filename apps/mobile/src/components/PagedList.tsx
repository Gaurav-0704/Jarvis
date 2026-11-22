import type { ReactElement } from 'react';
import { ActivityIndicator, FlatList, RefreshControl, StyleSheet, Text } from 'react-native';

import { useTheme } from '@/theme';
import type { Paged } from '@/usePaged';

import { EmptyState } from './EmptyState';

export interface PagedListProps<T> {
  list: Paged<T>;
  keyOf(item: T): string;
  render(item: T): ReactElement;
  emptyTitle: string;
  emptyBody?: string;
  header?: ReactElement;
}

/** A refreshable, infinitely scrolling list with loading, empty and error states. */
export function PagedList<T>({ list, keyOf, render, emptyTitle, emptyBody, header }: PagedListProps<T>) {
  const t = useTheme();
  if (list.loading) {
    return <ActivityIndicator style={styles.flex} accessibilityLabel="Loading" />;
  }
  return (
    <FlatList
      data={list.items}
      keyExtractor={keyOf}
      renderItem={({ item }) => render(item)}
      contentContainerStyle={[styles.content, list.items.length === 0 && styles.flex]}
      refreshControl={
        <RefreshControl refreshing={list.refreshing} onRefresh={() => void list.refresh()} />
      }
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
      ListEmptyComponent={list.error ? undefined : <EmptyState title={emptyTitle} body={emptyBody} />}
    />
  );
}

const styles = StyleSheet.create({
  flex: { flexGrow: 1 },
  content: { padding: 12, gap: 8 },
  error: { padding: 8, textAlign: 'center' },
});
