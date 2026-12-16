/**
 * Check email when the app opens (#349): on open and each time the app comes
 * back to the foreground (on web, the page becomes visible), ask the server
 * for a check. The server decides (one every 2 minutes, no duplicate jobs,
 * nothing while the kill switch is on). The tab header stays quiet while it
 * runs and says "Email checked 1:56 PM" after (#628); the screens that show what a check
 * writes reload if open (they opt in, #371): an open email, Settings > Google
 * and the activity log.
 */
import { useEffect, useState } from 'react';
import { AppState, Text, View } from 'react-native';

import type { ApiClient } from '@/api/client';
import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';

type Call = <T>(fn: (api: ApiClient) => Promise<T>) => Promise<T>;

export const CHECKING_TEXT = 'Checking email…';
/** How often to ask whether the check is done, and when to stop asking. */
export const POLL_MS = 4_000;
export const GIVE_UP_MS = 3 * 60_000;

const listeners = new Set<() => void>();

/** Run `fn` when an email check finishes. Returns the unsubscribe. */
export function onEmailChecked(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function emailChecked(): void {
  for (const fn of [...listeners]) fn();
}

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * One check: ask, then, while the server says a check is running, wait for
 * it. True if a check ran to the end (screens were told to reload).
 * `cancelled`: stop waiting (signed out, or the app shell went away).
 */
export async function checkOnce(
  call: Call,
  setChecking: (on: boolean) => void,
  sleep: (ms: number) => Promise<void> = wait,
  now: () => number = Date.now,
  cancelled: () => boolean = () => false,
): Promise<boolean> {
  const first = await call((api) => api.checkEmail());
  if (!first.checking) return false;
  setChecking(true);
  const start = now();
  try {
    while (now() - start < GIVE_UP_MS) {
      await sleep(POLL_MS);
      if (cancelled()) return false;
      if (!(await call((api) => api.emailCheckStatus())).checking) {
        emailChecked();
        return true;
      }
    }
    return false;
  } finally {
    setChecking(false);
  }
}

/** `owner`: the signed-in owner's id, or null when signed out. Returns
 * whether a check is running. */
export function useEmailCheckOnOpen(call: Call, owner: string | null): boolean {
  const [checking, setChecking] = useState(false);
  useEffect(() => {
    if (!owner) return;
    let live = true;
    // Per sign-in: a cancelled check still finishing never blocks the next.
    let busy = false;
    const show = (on: boolean) => {
      if (live) setChecking(on);
    };
    const run = () => {
      if (busy) return;
      busy = true;
      checkOnce(call, show, wait, Date.now, () => !live)
        .catch(() => undefined) // offline or signed out: the next open tries again
        .finally(() => {
          busy = false;
        });
    };
    run();
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active') run();
    });
    return () => {
      live = false;
      setChecking(false); // a check still waiting won't clear it
      sub?.remove();
    };
  }, [call, owner]);
  return checking;
}

/** The small "Checking email…" strip. */
export function EmailCheckBanner({ checking }: { checking: boolean }) {
  const t = useTheme();
  if (!checking) return null;
  return (
    <View style={{ paddingVertical: 4, paddingHorizontal: 8, backgroundColor: t.surface }}>
      <Text
        accessibilityRole="text"
        accessibilityLiveRegion="polite"
        style={{ color: t.muted, fontSize: 13 }}
      >
        {CHECKING_TEXT}
      </Text>
    </View>
  );
}

/** What the tab header says about email checks (#628): nothing while the
 * automatic check on open runs (it reads as stuck when it runs every few
 * minutes), then a quiet "Email checked 1:56 PM" once one finishes. */
export function checkedText(at: Date): string {
  return `Email checked ${at.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}`;
}

/** The tab header's quiet email-check line. */
export function EmailCheckStatus() {
  const t = useTheme();
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);
  useEffect(() => onEmailChecked(() => setCheckedAt(new Date())), []);
  return (
    <View style={{ paddingHorizontal: space.lg }}>
      <Text style={[type.caption, { color: t.muted }]}>{checkedAt ? checkedText(checkedAt) : ''}</Text>
    </View>
  );
}
