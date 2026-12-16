import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { Text } from 'react-native';

import { refreshBadges } from '@/badges';
import { ApiError } from '@/api/client';
import type { Approval } from '@/api/client';
import { ApprovalCard } from '@/approvals/ApprovalCard';
import { ApprovalSummary } from '@/approvals/ApprovalSummary';
import { useAuth } from '@/auth/AuthContext';
import { appHref } from '@/navigation';
import { PagedList } from '@/components/PagedList';
import { Screen } from '@/components/Screen';
import { useTheme } from '@/theme';
import { usePaged } from '@/usePaged';

/** How often an approved card checks what the executor did (#370). */
export const POLL_MS = 2000;
/** It stops checking after this many tries (about two minutes). */
export const POLL_TRIES = 60;

function messageFor(err: unknown): string {
  if (err instanceof Error && err.name === 'NotAllowedError') return 'The passkey prompt was cancelled.';
  if (err instanceof Error && err.message.startsWith('This request changed')) return err.message;
  if (err instanceof ApiError) {
    if (err.detail === 'expired') return 'This approval expired.';
    if (err.detail === 'not_pending') return 'This was already decided.';
    if (err.detail === 'not_reproposable') {
      return 'Already proposed again and approved, or it cannot be proposed again.';
    }
    return `The server returned an error (${err.status}).`;
  }
  return 'Something went wrong.';
}

/** Approved, and the executor hasn't finished with it yet. A standing
 * approval or a record-only one never goes to the executor: nothing to wait for. */
export function running(a: Approval): boolean {
  const exec = a.exec_status ?? 'none';
  if (a.status !== 'approved' || !a.executable || a.mode === 'standing') return false;
  return exec === 'none' || exec === 'executing';
}

/** One approval with its own Approve (passkey) and Reject actions. The card
 * just approved here follows the executor until it is done, failed or
 * refused, so a refusal shows without a reload (#370). Cards loaded already
 * approved don't poll: the list shows their state when it is refreshed. */
export function LiveApproval({ approval, pollMs = POLL_MS }: { approval: Approval; pollMs?: number }) {
  const t = useTheme();
  const { call, approve } = useAuth();
  const [current, setCurrent] = useState(approval);
  const [next, setNext] = useState<Approval | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [approvedHere, setApprovedHere] = useState(false);

  const waiting = approvedHere && running(current);
  useEffect(() => {
    if (!waiting) return;
    let stopped = false;
    let tries = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      tries += 1;
      try {
        const fresh = await call((api) => api.approval(current.id));
        if (stopped) return;
        setCurrent(fresh);
        if (!running(fresh)) return;
      } catch {
        if (stopped) return; // offline for a moment: keep trying
      }
      if (tries < POLL_TRIES) timer = setTimeout(() => void tick(), pollMs);
    };
    timer = setTimeout(() => void tick(), pollMs);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [waiting, current.id, call, pollMs]);

  async function act(run: () => Promise<Approval>, done: (a: Approval) => void = setCurrent) {
    setBusy(true);
    setError(null);
    try {
      done(await run());
    } catch (err) {
      setError(messageFor(err));
    } finally {
      setBusy(false);
      refreshBadges(); // the Approvals count changed (or may have): show it now (#390)
    }
  }

  return (
    <>
      <ApprovalCard
        approval={current}
        busy={busy}
        onApprove={() =>
          void act(
            () => approve(current.id, current.payload),
            (a) => {
              setCurrent(a);
              setApprovedHere(true);
            },
          )
        }
        onReject={() => void act(() => call((api) => api.rejectApproval(current.id)))}
        onProposeAgain={
          next ? undefined : () => void act(() => call((api) => api.proposeAgain(current.id)), setNext)
        }
      />
      {error && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          {error}
        </Text>
      )}
      {next && (
        <>
          <Text style={{ color: t.muted }}>Proposed again. The new request needs your passkey:</Text>
          <LiveApproval approval={next} pollMs={pollMs} />
        </>
      )}
    </>
  );
}

/** Approvals tab: summaries only (Phase 12 D10). Approve is only on the
 * full card a row opens, after the whole diff (D5); there is no batch,
 * swipe or long-press approve here (#30, ADR 0022). */
export default function ApprovalsScreen() {
  const router = useRouter();
  const list = usePaged<Approval, string>('approvals', async (api, cursor) => {
    const page = await api.approvals({ cursor });
    return { items: page.items, next: page.next_cursor };
  });
  return (
    <Screen>
      <PagedList
        list={list}
        keyOf={(a) => a.id}
        emptyTitle="Nothing waiting for approval"
        emptyBody="Anything that leaves the system (an email draft, a calendar event) waits here for your yes."
        render={(a) => (
          <ApprovalSummary
            approval={a}
            // Through appHref: a bare "/approval…" loses its "/app" on the web (#363).
            onOpen={() => router.push(appHref(`/approval/${encodeURIComponent(a.id)}`) as never)}
          />
        )}
      />
    </Screen>
  );
}
