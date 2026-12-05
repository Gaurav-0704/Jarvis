import { useSyncExternalStore } from 'react';

/**
 * Whether the core answered recently (#145, owner decision D6).
 *
 * The core runs on the owner's laptop, which sleeps. Every API response
 * (any status) marks it reachable and stores the time; a request that can't
 * reach it at all marks it unreachable. Only that time is stored on the
 * device: no data, no token.
 */
export const LAST_CONTACT_KEY = 'core.lastContact';

type Listener = () => void;
const listeners = new Set<Listener>();
let reachable = true;

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

function emit(): void {
  for (const listener of listeners) listener();
}

/** The core answered (any HTTP status). */
export function markReachable(now: number = Date.now()): void {
  try {
    storage()?.setItem(LAST_CONTACT_KEY, String(now));
  } catch {
    // Private browsing may refuse storage; the banner just shows no time.
  }
  if (!reachable) {
    reachable = true;
    emit();
  }
}

/** A request couldn't reach the core (network error). */
export function markUnreachable(): void {
  if (reachable) {
    reachable = false;
    emit();
  }
}

export function isReachable(): boolean {
  return reachable;
}

/** When the core last answered on this device, if ever. */
export function lastContact(): Date | null {
  const raw = storage()?.getItem(LAST_CONTACT_KEY);
  const ms = raw ? Number(raw) : NaN;
  return Number.isFinite(ms) && ms > 0 ? new Date(ms) : null;
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function two(n: number): string {
  return String(n).padStart(2, '0');
}

/** "Last seen 14:05", "Last seen yesterday 22:40", "Last seen Dec 3, 22:40". */
export function lastSeenText(last: Date | null, now: Date = new Date()): string | null {
  if (!last) return null;
  const time = `${two(last.getHours())}:${two(last.getMinutes())}`;
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(last)) / 86_400_000);
  if (days <= 0) return `Last seen ${time}`;
  if (days === 1) return `Last seen yesterday ${time}`;
  const month = last.toLocaleString('en-US', { month: 'short' });
  return `Last seen ${month} ${last.getDate()}, ${time}`;
}

/** Re-renders when reachability changes. */
export function useReachable(): boolean {
  return useSyncExternalStore(subscribe, isReachable, isReachable);
}

/** Tests only. */
export function resetForTests(): void {
  reachable = true;
  listeners.clear();
  storage()?.removeItem(LAST_CONTACT_KEY);
}
