/**
 * Load a newest-first paged list from the core: first page, refresh and
 * "load more", with errors surfaced as text. Requests go through
 * `useAuth().call`, so a 401 signs out and a step-up is handled.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError } from '@/api/client';
import type { ApiClient } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';

export interface PageResult<T, C> {
  items: T[];
  next: C | null;
}

export interface Paged<T> {
  items: T[];
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  hasMore: boolean;
  refresh(): Promise<void>;
  /** Fetch the first page and merge it in by id, keeping older pages (#76).
   * Without ``idOf`` it's the same as ``refresh``. */
  refreshTop(): Promise<void>;
  loadMore(): Promise<void>;
  /** Insert items at the top (newest first), e.g. after posting. */
  prepend(items: T[]): void;
  /** Drop items that match, e.g. after they move to another filter. */
  remove(match: (item: T) => boolean): void;
  /** Put ``item`` in place of the first item that matches. */
  replace(match: (item: T) => boolean, item: T): void;
}

/** Said for an item that no longer exists: retrying can't help (#628). */
export const REMOVED = 'This was removed.';
/** Said when an item changed before the action reached it (#628). */
/** Said when the owner cancels (or lets time out) a passkey check. */
export const PASSKEY_CANCELLED = 'The passkey check was cancelled, so nothing was changed.';
export const CHANGED = 'This was already changed. The list now shows it as it is.';

export function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 404) return REMOVED;
    return `Couldn't load (${err.status}). Pull to retry.`;
  }
  return "Couldn't reach the server. Pull to retry.";
}

/** An action that failed, in words: a removed or already-changed item is
 * said plainly, with no status code (#628); the caller reloads then. */
export function actionError(err: unknown, verb: string): string {
  if (err instanceof ApiError) {
    if (err.status === 404) return REMOVED;
    if (err.status === 409) return CHANGED;
    return `Couldn't ${verb} (${err.status}). Try again.`;
  }
  // The passkey prompt of a step-up was cancelled or timed out: the server
  // was never asked, so don't blame the connection (#645 review).
  if (err instanceof Error && err.name === 'NotAllowedError') return PASSKEY_CANCELLED;
  return `Couldn't reach the server, so nothing was changed. Try again.`;
}

/** Whether the list should be reloaded after ``err`` (the item moved on). */
export function staleItem(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 404 || err.status === 409);
}

/**
 * @param key  identifies the list (e.g. a filter or thread id); the list
 *             reloads from the first page whenever it changes.
 */
export function usePaged<T, C>(
  key: string,
  fetchPage: (api: ApiClient, cursor: C | null) => Promise<PageResult<T, C>>,
  idOf?: (item: T) => string,
): Paged<T> {
  const { call } = useAuth();
  const [items, setItems] = useState<T[]>([]);
  const [next, setNext] = useState<C | null>(null);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fetchRef = useRef(fetchPage);
  // Every replace-load starts a new generation; responses from an older
  // generation (a previous filter or thread) are dropped, never applied.
  const generation = useRef(0);
  const appending = useRef(false);

  useEffect(() => {
    fetchRef.current = fetchPage;
  });

  const load = useCallback(
    async (cursor: C | null, mode: 'replace' | 'append') => {
      if (mode === 'append' && appending.current) return;
      const gen = mode === 'replace' ? ++generation.current : generation.current;
      if (mode === 'append') appending.current = true;
      try {
        const page = await call((api) => fetchRef.current(api, cursor));
        if (gen !== generation.current) return; // stale
        setItems((prev) => (mode === 'replace' ? page.items : [...prev, ...page.items]));
        setNext(page.next);
        setError(null);
      } catch (err) {
        if (gen === generation.current) setError(errorText(err));
      } finally {
        if (mode === 'append') appending.current = false;
      }
    },
    [call],
  );

  useEffect(() => {
    let active = true;
    void load(null, 'replace').finally(() => {
      if (active) setLoadedKey(key);
    });
    return () => {
      active = false;
    };
  }, [load, key]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    await load(null, 'replace');
    setRefreshing(false);
  }, [load]);

  const idRef = useRef(idOf);
  useEffect(() => {
    idRef.current = idOf;
  });

  const refreshTop = useCallback(async () => {
    const id = idRef.current;
    if (!id) return refresh();
    const gen = generation.current;
    try {
      const page = await call((api) => fetchRef.current(api, null));
      if (gen !== generation.current) return; // the list changed meanwhile
      const fresh = new Set(page.items.map(id));
      setItems((prev) => [...page.items, ...prev.filter((i) => !fresh.has(id(i)))]);
      setError(null);
    } catch (err) {
      if (gen === generation.current) setError(errorText(err));
    }
  }, [call, refresh]);

  const loadMore = useCallback(async () => {
    if (next !== null) await load(next, 'append');
  }, [load, next]);

  const prepend = useCallback((fresh: T[]) => setItems((prev) => [...fresh, ...prev]), []);

  return {
    items,
    loading: loadedKey !== key,
    refreshing,
    error,
    hasMore: next !== null,
    refresh,
    refreshTop,
    loadMore,
    prepend,
    remove: (match: (item: T) => boolean) => setItems((prev) => prev.filter((i) => !match(i))),
    replace: (match: (item: T) => boolean, item: T) =>
      setItems((prev) => prev.map((i) => (match(i) ? item : i))),
  };
}
