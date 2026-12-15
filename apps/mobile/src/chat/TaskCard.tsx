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
import { Badge } from '@/components/Card';
import { PlanConfirm } from '@/tasks/PlanConfirm';
import { useTheme } from '@/theme';
import { radius, space, tabularNumbers, type } from '@/themeTokens';

/** How often a working task is checked, and when checks slow down. */
export const TASK_POLL_MS = 2000;
export const TASK_SLOW_POLL_MS = 10_000;
export const TASK_SLOW_AFTER_MS = 3 * 60_000;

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
  const [version, setVersion] = useState(0);
  const started = useRef(0);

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
    // One check at a time: the next is scheduled once this one answers.
    const tick = () => {
      void load().then((p) => {
        if (!active || !live) return;
        if (p && p.state !== 'working') return;
        const slow = Date.now() - started.current > TASK_SLOW_AFTER_MS;
        timer = setTimeout(tick, slow ? TASK_SLOW_POLL_MS : TASK_POLL_MS);
      });
    };
    started.current = Date.now();
    tick();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [load, live, kick]);

  const working = progress === null || progress.state === 'working';
  const elapsed = useElapsed(live && working, kick);
  const open = (focus?: 'suggestions') =>
    router.push({
      pathname: '/task/[id]',
      params: focus ? { id: taskId, focus } : { id: taskId },
    });

  const step = progress ? nextStep(progress) : null;
  const waiting = progress?.answers.some((a) => a.verification) ?? false;

  return (
    <View
      style={[styles.card, { backgroundColor: t.surface, borderColor: t.border }]}
      accessibilityLabel={working ? 'Task working' : 'Task result'}
    >
      <View style={styles.head}>
        <Orb working={live && working} size={20} />
        <Text style={[type.label, { color: t.text, flex: 1 }]}>
          {working ? 'Working on it' : step ? 'Needs a next step' : 'Done'}
        </Text>
        {working && live ? (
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

      {working && <PlanConfirm taskId={taskId} version={version} />}

      {progress?.answers.map((a) =>
        a.body.trim() ? (
          <View key={a.id} style={styles.answer}>
            <Text style={[type.body, { color: t.text }]} selectable>
              {a.body}
            </Text>
            {a.verification ? (
              <VerificationBadge verification={a.verification} />
            ) : a.unverified ? (
              <Badge label="Not verified" tone="neutral" />
            ) : null}
          </View>
        ) : null,
      )}

      {step && !working ? (
        <View style={[styles.next, { backgroundColor: t.warnSoft }]} accessible accessibilityRole="alert">
          <Text style={[type.callout, { color: t.text }]}>{step}</Text>
        </View>
      ) : null}

      {error && !progress ? (
        <Text style={[type.caption, { color: t.danger }]}>
          Couldn{'’'}t load this task{'’'}s progress.
        </Text>
      ) : null}

      <View style={styles.actions}>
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
  next: { borderRadius: radius.control, padding: space.md },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm },
});
