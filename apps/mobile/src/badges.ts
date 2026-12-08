/**
 * The Approvals tab badge (#390): how many approvals wait for the owner.
 * It comes from `GET /badges`, which marks nothing seen (listing approvals
 * would, and that stops their push reminders). It refreshes when a tab is
 * opened, when the app comes back to the foreground, when an email check
 * finishes, when something calls `refreshBadges()` (the job wake-up, an
 * approval decided), and every minute while the app is in the foreground.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';

import type { ApiClient } from '@/api/client';
import { onEmailChecked } from '@/google/emailCheck';

type Call = <T>(fn: (api: ApiClient) => Promise<T>) => Promise<T>;

export const BADGE_POLL_MS = 60_000;

const listeners = new Set<() => void>();

/** Ask every badge to reload now. */
export function refreshBadges(): void {
  for (const fn of [...listeners]) fn();
}

/** The accessible label for the Approvals tab. */
export function approvalsLabel(waiting: number): string {
  return waiting > 0 ? `Approvals, ${waiting} waiting` : 'Approvals';
}

/** The pending-approval count for the signed-in `owner` (0 when signed out
 * or on an error: the badge never blocks the bar). Returns it and `reload`. */
export function useApprovalsWaiting(call: Call, owner: string | null): { waiting: number; reload: () => void } {
  // Kept with the owner it belongs to: another sign-in never shows it.
  const [count, setCount] = useState<{ owner: string; n: number } | null>(null);
  const [tick, setTick] = useState(0);
  // One request at a time: a reload asked for while one is in flight (the
  // first tab focus on mount, say) runs once, after it.
  const inFlight = useRef(false);
  const again = useRef(false);
  const reload = useCallback(() => {
    if (inFlight.current) again.current = true;
    else setTick((n) => n + 1);
  }, []);

  useEffect(() => {
    if (!owner) return;
    let live = true;
    inFlight.current = true;
    call((api) => api.badges())
      .then((b) => live && setCount({ owner, n: Math.max(0, b.approvals_waiting) }))
      .catch(() => undefined) // keep the last count
      .finally(() => {
        inFlight.current = false;
        if (live && again.current) {
          again.current = false;
          setTick((n) => n + 1);
        }
      });
    return () => {
      live = false;
      inFlight.current = false;
      again.current = false;
    };
  }, [call, owner, tick]);

  useEffect(() => {
    if (!owner) return;
    listeners.add(reload);
    const offChecked = onEmailChecked(reload);
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active') reload();
    });
    const timer = setInterval(() => {
      if (AppState.currentState === 'active' || AppState.currentState == null) reload();
    }, BADGE_POLL_MS);
    return () => {
      listeners.delete(reload);
      offChecked();
      sub?.remove();
      clearInterval(timer);
    };
  }, [owner, reload]);

  return { waiting: owner && count?.owner === owner ? count.n : 0, reload };
}
