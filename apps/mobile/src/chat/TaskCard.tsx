/**
 * A task started from chat, shown in the chat under the owner's message
 * (Phase 12 slice 4): the plan (its scope), live progress while it works,
 * then the answer itself, with its verification chip and sources. When a
 * turn ends without a usable answer it says why, in code's words, and
 * offers the next step (add detail, open the task) instead of a dead end.
 *
 * Read-only: it uses the task's existing endpoints (turn, messages,
 * confirmation). Nothing here approves or sends anything.
 */
import { useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import type { ApiClient } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Orb } from '@/chat/Orb';
import { nextStep, readProgress } from '@/chat/taskProgress';
import type { TaskProgress } from '@/chat/taskProgress';
import { VerificationBadge } from '@/chat/VerificationBadge';
import { Button } from '@/components/Button';
import { PlanConfirm } from '@/tasks/PlanConfirm';
import { useTheme } from '@/theme';
import { radius, space, tabularNumbers, type } from '@/themeTokens';

/** How often a working task is checked, and when checks slow down. */
export const TASK_POLL_MS = 2000;
export const TASK_SLOW_POLL_MS = 10_000;
export const TASK_SLOW_AFTER_MS = 3 * 60_000;
/** A card stops following after this long (the server's run deadline is 10 min). */
export const TASK_FOLLOW_LIMIT_MS = 15 * 60_000;
/** Failed checks back off (2 s, 4 s, 8 s …, at most 30 s) and stop after this many in a row. */
export const TASK_MAX_ERRORS = 5;

/** Oldest first, as the card reads them (pages come newest first). */
export async function loadTask(api: ApiClient, taskId: string): Promise<TaskProgress> {
  const [turn, page] = await Promise.all([api.taskTurn(taskId), api.taskMessages(taskId)]);
  return readProgress([...page.items].reverse(), turn);
}

/** Seconds since `on` became true (or `restart` changed), ticking once a second. */
function useElapsed(on: boolean, restart: number): number {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!on) return;
    const start = Date.now();
    const id = setInterval(() => setElapsed(Math.round((Date.now() - start) / 1000)), 1000);
    return () => {
      clearInterval(id);
      setElapsed(0);
    };
  }, [on, restart]);
  return elapsed;
}

export function TaskCard({
  taskId,
  live,
  kick = 0,
  onAddDetail,
}: {
  taskId: string;
  /** Keep checking while it works (the latest few cards); others load once. */
  live: boolean;
  /** Changes when the owner posts to this task: follow it again. */
  kick?: number;
  /** Reply in this task from the chat composer. */
  onAddDetail(taskId: string): void;
}) {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const [error, setError] = useState(false);
  /** Following stopped: too many failed checks, or past the time limit. */
  const [stopped, setStopped] = useState(false);
  const [version, setVersion] = useState(0);
  const [retry, setRetry] = useState(0);
  const started = useRef(0);
  // A card the owner just added detail to follows the new turn, however old.
  const follow = live || kick > 0;

  const load = useCallback(
    () =>
      call((api) => loadTask(api, taskId)).then(
        (p) => {
          setProgress(p);
          setError(false);
          setVersion((v) => v + 1);
          return p;
        },
        () => {
          setError(true);
          return null;
        },
      ),
    [call, taskId],
  );

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let errors = 0;
    started.current = Date.now();
    // One check at a time: the next is scheduled once this one answers.
    const tick = () => {
      void load().then((p) => {
        if (!active) return;
        const age = Date.now() - started.current;
        if (p === null) {
          errors += 1;
          if (errors >= TASK_MAX_ERRORS) return setStopped(true);
          timer = setTimeout(tick, Math.min(TASK_POLL_MS * 2 ** errors, 30_000));
          return;
        }
        errors = 0;
        if (!follow || p.state !== 'working') return;
        if (age > TASK_FOLLOW_LIMIT_MS) return setStopped(true);
        timer = setTimeout(tick, age > TASK_SLOW_AFTER_MS ? TASK_SLOW_POLL_MS : TASK_POLL_MS);
      });
    };
    tick();
    return () => {
      active = false;
      clearTimeout(timer);
      setStopped(false);
    };
  }, [load, follow, kick, retry]);

  const working = progress !== null && progress.state === 'working';
  const failedLoad = progress === null && error;
  const elapsed = useElapsed(follow && working && !stopped, kick);
  const open = (focus?: 'suggestions') =>
    router.push({
      pathname: '/task/[id]',
      params: focus ? { id: taskId, focus } : { id: taskId },
    });

  const step = progress ? nextStep(progress) : null;
  const waiting = progress?.answers.some((a) => a.verification) ?? false;

  return (
    <View style={[styles.card, { backgroundColor: t.surface, borderColor: t.border }]}>
      <View style={styles.head}>
        <Orb working={follow && working && !stopped} size={20} />
        <Text style={[type.label, { color: t.text, flex: 1 }]}>
          {failedLoad
            ? 'Couldn’t check on this task'
            : progress === null
              ? 'Checking on it…'
              : working
                ? stopped
                  ? 'Still working'
                  : 'Working on it'
                : step
                  ? 'Needs a next step'
                  : 'Done'}
        </Text>
        {working && follow && !stopped ? (
          <Text
            style={[type.caption, tabularNumbers, { color: t.muted }]}
            accessibilityLabel={`${elapsed} seconds`}
          >
            {`${elapsed} s`}
          </Text>
        ) : null}
      </View>

      {progress?.plan ? (
        <Text style={[type.callout, { color: t.muted }]}>
          <Text style={{ fontWeight: '600', color: t.text }}>Plan: </Text>
          {progress.plan}
        </Text>
      ) : null}

      {/* The CEO's hand-off ("I've asked Life Admin…") is the plan, not the
          answer: quiet text, its budget line as a caption, no chip (#621). */}
      {progress?.planNote ? (
        <View style={styles.planNote}>
          <Text style={[type.callout, { color: t.muted }]}>{progress.planNote.body}</Text>
          <Text style={[type.caption, { color: t.muted }]}>{progress.planNote.budget}</Text>
        </View>
      ) : null}

      {progress?.asked ? (
        <Text style={[type.callout, { color: t.muted }]}>
          <Text style={{ fontWeight: '600', color: t.text }}>You added: </Text>
          {progress.asked}
        </Text>
      ) : null}

      {working && (
        <View
          accessibilityRole="progressbar"
          accessibilityLabel="Progress"
          aria-live="polite"
          style={styles.steps}
        >
          {(progress?.steps.length ? progress.steps : ['Starting…']).map((s, i, all) => (
            <Text
              key={`${i}-${s}`}
              style={[type.caption, { color: i === all.length - 1 ? t.text : t.muted }]}
            >
              {`${i === all.length - 1 ? '●' : '✓'} ${s}`}
            </Text>
          ))}
        </View>
      )}

      <PlanConfirm taskId={taskId} version={version} />

      {/* The answer is announced when it arrives (a polite live region). */}
      <View style={styles.answers} accessibilityLiveRegion="polite" aria-live="polite">
        {progress?.answers.map((a) =>
          a.body.trim() ? (
            <View key={a.id} style={styles.answer}>
              <Text style={[type.body, { color: t.text }]} selectable>
                {a.body}
              </Text>
              {/* Every answer says whether it was checked: one with no
                  verification is "Not checked" (neutral), marker or not (#651 review). */}
              <VerificationBadge verification={a.verification} />
              {a.budget ? <Text style={[type.caption, { color: t.muted }]}>{a.budget}</Text> : null}
            </View>
          ) : null,
        )}
      </View>

      {step && !working ? (
        <View style={[styles.next, { backgroundColor: t.warnSoft }]} accessible accessibilityRole="alert">
          <Text style={[type.callout, { color: t.text }]}>{step}</Text>
        </View>
      ) : null}

      {failedLoad ? (
        <Text accessibilityRole="alert" style={[type.callout, { color: t.danger }]}>
          {stopped
            ? 'Its progress couldn’t be loaded. Check again, or open the task.'
            : 'Its progress couldn’t be loaded. Trying again…'}
        </Text>
      ) : null}
      {working && stopped ? (
        <Text style={[type.callout, { color: t.muted }]}>
          This is taking longer than usual. Check again, or open the task to follow it.
        </Text>
      ) : null}

      <View style={styles.actions}>
        {stopped ? (
          <Button label="Check again" tone="secondary" onPress={() => setRetry((n) => n + 1)} />
        ) : null}
        {stopped || failedLoad ? <Button label="Open the task" tone="ghost" onPress={() => open()} /> : null}
        {waiting && !working ? (
          <Button label="Review suggestions" tone="primary" onPress={() => open('suggestions')} />
        ) : null}
        {step && !working ? (
          <Button label="Add detail" tone="primary" onPress={() => onAddDetail(taskId)} />
        ) : null}
        {step && !working && progress && progress.heldBack > 0 ? (
          <Button label="Review held items" tone="secondary" onPress={() => open()} />
        ) : null}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    borderWidth: 1,
    borderRadius: radius.card,
    padding: space.lg,
    gap: space.sm,
    marginTop: space.xs,
  },
  head: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  steps: { gap: space.xxs },
  answer: { gap: space.xs },
  answers: { gap: space.sm },
  planNote: { gap: space.xxs },
  next: { borderRadius: radius.control, padding: space.md },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm },
});
