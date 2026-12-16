/**
 * What a task started from chat has done so far, read from its own thread
 * and its turn state (Phase 12 slice 4). The chat shows this under the
 * owner's message, so the answer lands where the question was asked instead
 * of only in the task's thread.
 *
 * Everything here is display: the words are the server's (code-written
 * notes, the CEO's reply, the verified suggestions). Nothing is invented,
 * and message text stays plain text (rule 7).
 */
import type { Message, TaskTurn, Verification } from '@/api/client';

import { NOTHING_MORE, splitBudget } from './budgetLine';

/** The task's first note, written by code when the router hands off. */
const PLAN_PREFIX = 'Task started. Scope: ';
/** Code's marker on the CEO's free-text reply (personal.REPLY_NOT_VERIFIED). */
export const REPLY_NOT_VERIFIED = '(This reply isn’t verified. Only suggestions are.)';
const REPLY_NOT_VERIFIED_ASCII = "(This reply isn't verified. Only suggestions are.)";
const HELD_BACK = /(\d+) suggestions? outside what you asked for (?:was|were) held back/;

export interface Answer {
  id: string;
  body: string;
  /** The desk's check, when this message carries one (suggestions). */
  verification: Verification | null;
  /** Code marked this reply as not verified (the CEO's own words). */
  unverified: boolean;
  /** Code's "Model budget: …" line, shown as a quiet detail (#621). */
  budget: string | null;
}

/** The CEO's plan for the turn ("I've asked Life Admin…"), with code's
 * budget line: what will happen, not the answer (#621). */
export interface PlanNote {
  body: string;
  budget: string;
}

export interface TaskProgress {
  /** The scope the router set: what the task will do. */
  plan: string | null;
  /** Code's progress notes for the latest turn, first line each ("Asking Life Admin."). */
  steps: string[];
  /** The CEO's plan reply for the latest turn, when it handed the work on. */
  planNote: PlanNote | null;
  /** The replies of the latest turn, oldest first. */
  answers: Answer[];
  /** Suggestions the scope guard held back in the latest turn. */
  heldBack: number;
  state: TaskTurn['state'];
  /** Why the turn stopped or failed, in code's words. */
  note: string | null;
  /** What the owner last wrote in the task ("Add detail"), if anything. */
  asked: string | null;
}

/** Code's not-verified marker off the end of a reply (after its budget
 * line is split off), and whether it was there. */
export function stripUnverified(body: string): { body: string; unverified: boolean } {
  for (const marker of [REPLY_NOT_VERIFIED, REPLY_NOT_VERIFIED_ASCII]) {
    if (body.trimEnd().endsWith(marker)) {
      return {
        body: body.trimEnd().slice(0, -marker.length).trimEnd(),
        unverified: true,
      };
    }
  }
  return { body, unverified: false };
}

/**
 * Read a task thread (oldest first) and its turn. Only the latest turn
 * counts: the messages after the owner's last message in the thread (a
 * task started from chat has none at first, so all of them).
 */
export function readProgress(messages: readonly Message[], turn: TaskTurn): TaskProgress {
  const first = messages.find((m) => m.role === 'system' && m.body.startsWith(PLAN_PREFIX));
  const plan = first ? first.body.slice(PLAN_PREFIX.length).trim() || null : null;
  let start = 0;
  messages.forEach((m, i) => {
    if (m.role === 'user') start = i + 1;
  });
  const latest = messages.slice(start);
  const asked = start > 0 ? messages[start - 1]!.body : null;
  const { state, note } = latestState(latest, turn, start > 0);
  const steps: string[] = [];
  const answers: Answer[] = [];
  let heldBack = 0;
  for (const m of latest) {
    const held = m.body.match(HELD_BACK);
    if (held) heldBack += Number(held[1]);
    if (m.role === 'system') {
      if (m === first || (note && m.body === note)) continue;
      const line = m.body.split('\n')[0]!.trim();
      if (line) steps.push(line);
    } else if (m.role === 'assistant') {
      // A checked message (suggestions, items) is never split: a budget-like
      // last line in it stays part of what was checked (#651 review).
      const { text, budget } = m.verification ? { text: m.body, budget: null } : splitBudget(m.body);
      const { body, unverified } = stripUnverified(text);
      answers.push({
        id: m.id,
        body,
        verification: m.verification ?? null,
        unverified,
        budget,
      });
    }
  }
  return { plan, steps, ...planApart(answers), heldBack, state, note, asked };
}

/**
 * The CEO's plan (#621): the turn's first reply, unchecked, ending with
 * code's budget line for a department ("Model budget: up to $X …"). It
 * says what will happen, not the answer. When no department was asked the
 * line says "nothing more for this reply": the CEO answered itself, so the
 * reply stays the answer (with the line as its footnote), from the first
 * poll on, with no flip when the turn ends.
 *
 * This reads code-written wording; a server-side message kind would be
 * sturdier (see the issue linked from #651).
 */
function planApart(answers: Answer[]): { planNote: PlanNote | null; answers: Answer[] } {
  const first = answers[0];
  if (!first || first.verification || first.budget === null || first.budget.startsWith(NOTHING_MORE)) {
    return { planNote: null, answers };
  }
  return { planNote: { body: first.body, budget: first.budget }, answers: answers.slice(1) };
}

/**
 * The state of the latest turn. The server's turn is the latest run's
 * outcome (#361), and a run is recorded before the post returns. But a
 * message the router answers itself (a reply, a pause, a budget note)
 * starts no run, so the turn then still describes the turn before it. A
 * stop note that isn't in the latest turn is such an older outcome.
 */
function latestState(
  latest: readonly Message[],
  turn: TaskTurn,
  ownerWrote: boolean,
): { state: TaskTurn['state']; note: string | null } {
  if (turn.state === 'working') return { state: 'working', note: null };
  const ended = turn.state === 'stopped' || turn.state === 'failed';
  const stale = ownerWrote && (ended ? !latest.some((m) => m.body === turn.note) : latest.length === 0);
  if (!stale) return { state: turn.state, note: ended ? turn.note : null };
  // Nothing answered the owner's newest message yet: its answer is coming.
  if (latest.length === 0) return { state: 'working', note: null };
  const last = latest[latest.length - 1]!;
  return last.role === 'system' ? { state: 'stopped', note: last.body } : { state: 'done', note: null };
}

/** The next step to offer when a turn ended without a usable answer. */
export function nextStep(p: TaskProgress): string | null {
  if (p.state === 'working') return null;
  if (p.heldBack > 0 && p.answers.every((a) => !a.body.trim() || HELD_BACK.test(a.body))) {
    const s = p.heldBack === 1 ? '' : 's';
    return `${p.heldBack} suggestion${s} went beyond what you asked, so ${p.heldBack === 1 ? 'it was' : 'they were'} held back. Review ${p.heldBack === 1 ? 'it' : 'them'} on the task, or ask again with the wider request.`;
  }
  if (p.state === 'failed') return p.note ?? 'This didn’t finish. Add detail or ask again.';
  if (p.state === 'stopped') return p.note ?? 'This stopped before an answer. Add detail or ask again.';
  if (p.answers.length === 0) return 'No answer came back. Add detail or ask again.';
  return null;
}
