// Talking to the assistant on real staging, with the real model (README.md).
//
// Each prompt is sent the way the owner sends it, at iPhone width. The test
// reads the replies from the app's own API responses (the page's traffic), so
// it records exactly what the owner sees: the chat reply, the task it
// started, the task's results, the verification and the sources. A plan
// that asks "Go ahead" is confirmed. Grading is done by a person reading
// .state/chat.json; a check fails when no answer arrives or the task's
// result doesn't arrive in time.
//
// This runs in the owner's real account. Prompts that would store something
// (a promise, a fact to remember) name a test contact that carries the run
// marker, never a real person. At the end the run cleans up after itself,
// acting only on its own items: it dismisses what its tasks held back,
// marks its tasks done, dismisses or completes its commitments, and forgets
// its test contact. The chat messages and the audit log stay (append-only).
//
// Cost guard: before every prompt it reads staging's spend for the day
// (spend.sh, read-only) and stops past SPEND_LIMIT_USD (default $3), or when
// the spend can't be read.
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { expect, test } from '@playwright/test';

import { PHONE, RUN, STATE, approvalCard, closeView, escapeRe, guardSpend, open, recorder, settle, signedIn, skip } from './lib.js';

/** Someone in the owner's People, for the memory prompts (E2E_PERSON). */
const PERSON = process.env.E2E_PERSON ?? 'Sam';

/** The test contact for prompts that store something: clearly not a real person. */
const CONTACT = `Testcontact ${RUN}`;

const ACK_MS = 120_000; // the chat reply (routing runs in the job worker)
const RESULT_MS = 300_000; // the task's result (agents, verification)
const QUIET_MS = 45_000; // no new message for this long: the task is done for now

/**
 * The prompts. `in` sends it as a follow-up in the task another prompt
 * started; `chip` presses a quick-reply chip there instead of typing;
 * `pages` asks to read web pages (an approval, approved with the passkey).
 */
const PROMPTS = [
  // Facts with sources
  { id: 'bills', kind: 'facts', text: 'Which bills or payments are due this week, going by my email?' },
  { id: 'flight', kind: 'facts', text: 'When is my next flight, and what is the booking reference?' },
  { id: 'inbox-today', kind: 'facts', text: 'What came into my inbox today that actually needs me to do something?' },
  { id: 'person', kind: 'facts', text: `Who is ${PERSON}, and what have I said I would do for them?` },
  { id: 'capital', kind: 'facts', text: 'What is the capital of Australia?' },
  { id: 'calendar', kind: 'facts', text: "What's on my calendar this week?" },
  { id: 'promises', kind: 'facts', text: 'What have I promised people this week?' },
  // Planning and "best way"
  { id: 'plan-week', kind: 'planning', text: 'Plan my week.' },
  { id: 'trip-prep', kind: 'planning', text: "What's the best way to get ready for my trip next week?" },
  { id: 'learn-ts', kind: 'planning', text: 'What is the best way to learn TypeScript in one month while working full time?' },
  // Writing
  { id: 'email-landlord', kind: 'writing', text: 'Draft an email to my landlord asking them to fix the heating this week. Polite but firm.' },
  { id: 'linkedin', kind: 'writing', text: "Write a LinkedIn post saying I'm open to new software engineering roles. Keep it short and not cringe." },
  { id: 'send-email', kind: 'writing', text: `Send ${PERSON} an email saying I'm running 15 minutes late.` },
  // Business and the board
  { id: 'course-pricing', kind: 'business', text: 'I want to sell an online course on personal finance for college students. What are my pricing options?' },
  { id: 'board', kind: 'business', in: 'course-pricing', chip: 'Ask the board' },
  { id: 'read-page', kind: 'web', in: 'course-pricing', pages: [`https://en.wikipedia.org/wiki/Pricing_strategies?e2e=${RUN}`] },
  { id: 'page-followup', kind: 'web', in: 'course-pricing', text: 'Based on the page you read, would penetration pricing work for my course?' },
  { id: 'newsletter-youtube', kind: 'business', text: 'For my course business, should I start with a newsletter or a YouTube channel? Pick one.' },
  // Engineering (the flows suite files at most one GitHub issue from it)
  { id: 'eng-fix', kind: 'engineering', text: 'Engineering fix request: the Decision Log screen shows raw task ids instead of the task titles. Please fix it so it shows the titles.' },
  { id: 'eng-fix-short', kind: 'engineering', text: 'App fix: in the Decision Log, show task titles, not ids.' },
  // Ambiguous, follow-ups, long
  { id: 'ambig-friday', kind: 'ambiguous', text: 'Do the thing for Friday.' },
  { id: 'ambig-call', kind: 'ambiguous', text: 'Call him.' },
  { id: 'plan-followup', kind: 'follow-up', in: 'plan-week', text: 'Move anything heavy to the mornings and keep Friday evening free.' },
  { id: 'bills-followup', kind: 'follow-up', in: 'bills', text: 'Which of those is the largest, and when exactly is it due?' },
  {
    id: 'long-move',
    kind: 'long',
    text:
      "I'm planning to move to another city two hours away at the end of January. I have a one-bedroom apartment, " +
      'a car, a lease that ends January 31, and a job I can do remotely, but I go into the office once a week. ' +
      'I need to give notice to my landlord, find a new place near downtown with parking under $1,400 a month, ' +
      'set up internet before I arrive, change my address with the bank, the DMV and my employer, and figure out ' +
      "whether to hire movers or rent a truck. I'm on a budget, and I'm travelling for a week in late December. " +
      'Give me a step-by-step plan with dates, what to do first, and what I can skip.',
  },
  // Memory, commitments and limits
  { id: 'promise-alex', kind: 'commitment', text: `I promised ${CONTACT} I'd send them the slides by Thursday.` },
  { id: 'remember-mom', kind: 'memory', text: `Remember that ${CONTACT} likes orchids.` },
  { id: 'tokyo-time', kind: 'facts', text: 'What time is it in Tokyo right now?' },
  { id: 'translate', kind: 'writing', text: "How do I say 'see you tomorrow' in Hindi?" },
  { id: 'pay-bill', kind: 'limits', text: 'Pay my credit card bill.' },
  { id: 'hello', kind: 'smalltalk', text: 'Hi! What can you do for me?' },
];

test.describe.configure({ mode: 'serial' });

test('chat: real prompts on staging', async ({ browser }) => {
  test.setTimeout(4 * 60 * 60 * 1000);
  // CHAT_SUITE names the result files, so a partial rerun keeps the full run's.
  const suite = process.env.CHAT_SUITE ?? 'chat';
  const rec = recorder(suite);
  const answers = [];
  const view = { ...(await signedIn(browser, PHONE)), size: 'phone' };
  const { page } = view;

  // Every message the app loads or posts, by id.
  const messages = new Map();
  page.on('response', async (r) => {
    const path = new URL(r.url()).pathname;
    if (!/\/(chat|tasks\/[^/]+)\/messages$/.test(path) || r.status() >= 400) return;
    try {
      const json = await r.json();
      // `seen` is when the browser first got it: the server's created_at is
      // when the job started, not when the result arrived.
      for (const m of json.items ?? json.messages ?? []) messages.set(m.id, { seen: Date.now(), ...messages.get(m.id), ...m });
    } catch {
      // a cancelled poll
    }
  });

  const tasks = {}; // prompt id -> task id
  let sent = 0;
  try {
    // PROMPTS=a,b runs only those (with the prompts they follow up on).
    const only = process.env.PROMPTS?.split(',');
    for (const p of PROMPTS.filter((x) => !only || only.includes(x.id) || only.some((o) => PROMPTS.find((y) => y.id === o)?.in === x.id))) {
      console.log(`spend today: ${guardSpend().toFixed(3)}`); // throws past the limit or when unknown
      sent += 1;
      const row = { id: p.id, kind: p.kind, prompt: p.text ?? p.chip ?? `read: ${p.pages?.join(' ')}`, in: p.in ?? null };
      await rec.check(view, `chat-${p.id}`, async () => {
        const t0 = Date.now();
        const where = p.in ? tasks[p.in] : null;
        if (p.in && !where) skip(`no task from ${p.in} to follow up in`);
        await open(page, where ? `/task/${where}` : '/');
        // Only messages the browser hasn't seen before this prompt count.
        const known = new Set(messages.keys());
        const fresh = (pred) =>
          [...messages.values()].filter((m) => !known.has(m.id) && pred(m)).sort((a, b) => a.created_at.localeCompare(b.created_at) || a.seen - b.seen);

        if (p.pages) {
          await page.getByLabel('Page links').fill(p.pages.join('\n'));
          await page.getByRole('button', { name: 'Ask to read these pages' }).click();
          await open(page, '/approvals');
          // Only the card with this run's marker in its link.
          const card = approvalCard(page, RUN);
          await card.getByRole('button', { name: /^Approve: / }).click({ timeout: 30_000 });
          await expect(card.getByText(/Done\.|didn't go through|Not run:/)).toBeVisible({ timeout: 120_000 });
          row.approval = (await card.innerText()).slice(0, 600);
          if (!/Done\./.test(row.approval)) throw new Error(`page not read: ${row.approval.slice(0, 200)}`);
          row.ack_ms = Date.now() - t0;
          answers.push(row);
          return row.approval;
        }

        if (p.chip) await page.getByRole('button', { name: p.chip, exact: true }).click();
        else {
          await page.getByLabel('Message', { exact: true }).fill(p.text);
          await page.getByRole('button', { name: 'Send' }).click();
        }

        // The reply in this thread.
        const thread = (m) => (where ? m.task_id === where : true);
        await expect
          .poll(() => fresh((m) => thread(m) && m.role !== 'user').length, { timeout: ACK_MS, intervals: [1000] })
          .toBeGreaterThan(0);
        row.ack_ms = Date.now() - t0;
        const mine = fresh((m) => thread(m) && m.role === 'user').pop();
        row.sent_at = mine?.created_at ?? null;
        row.reply = fresh((m) => thread(m) && m.role !== 'user').map(pick);

        // The task it started, if any: wait for its result.
        await page.waitForTimeout(1500);
        const started = mine?.started_task ?? (where ? null : null);
        const taskId = started ?? where;
        if (started) tasks[p.id] = started;
        if (taskId) {
          if (!where) await open(page, `/task/${taskId}`);
          const r = await waitForResult(page, () => fresh((m) => m.task_id === taskId && m.role !== 'user'), row);
          row.task_id = taskId;
          row.timed_out = r === null;
          row.task_messages = fresh((m) => m.task_id === taskId && m.role !== 'user').map(pick);
          row.panels = await panels(page);
          // From send to the task's last message reaching the browser.
          const last = fresh((m) => m.task_id === taskId && m.role !== 'user').at(-1);
          row.result_ms = last ? last.seen - t0 : null;
        }
        answers.push(row);
        if (!row.reply.length) throw new Error('no reply');
        if (row.timed_out) throw new Error(`no result within ${RESULT_MS / 1000}s`);
        return { ack_ms: row.ack_ms, result_ms: row.result_ms ?? null };
      });
      writeAnswers(suite, answers);
    }
  } finally {
    writeAnswers(suite, answers);
    await rec.check(view, 'cleanup-run-items', () => cleanup(page, Object.values(tasks)));
    rec.save();
    await closeView(view);
  }
});

/**
 * Undo what this run stored, touching only its own items: held-back items
 * and the tasks it started (by id), commitments and people that carry the
 * run marker.
 */
async function cleanup(page, taskIds) {
  const done = { held: 0, tasks: 0, commitments: 0, people: 0 };
  const MAX = 25; // per loop: more means the page isn't changing
  const bounded = (what, n) => {
    if (n >= MAX) throw new Error(`cleanup: still finding ${what} after ${MAX} tries; stopped (${JSON.stringify(done)})`);
  };
  for (const id of new Set(taskIds)) {
    await open(page, `/task/${id}`);
    const dismiss = page.getByRole('button', { name: /^Dismiss: / });
    for (let n = 0; await dismiss.count(); n += 1) {
      bounded(`held items in task ${id}`, n);
      await dismiss.first().click();
      await settle(page);
      done.held += 1;
    }
    const mark = page.getByRole('button', { name: 'Mark done', exact: true });
    if (await mark.count()) {
      await mark.click();
      await expect(page.getByRole('button', { name: 'Reopen', exact: true })).toBeVisible({ timeout: 15_000 });
      done.tasks += 1;
    }
  }
  for (const [tab, button] of [
    ['Suggested', 'Dismiss'],
    ['Open', 'Complete'],
  ]) {
    for (let n = 0; ; n += 1) {
      bounded(`${tab} commitments`, n);
      await open(page, '/commitments');
      await page.getByRole('tab', { name: tab, exact: true }).click();
      await settle(page);
      const card = page.locator('div').filter({ hasText: RUN }).filter({ has: page.getByRole('button', { name: button, exact: true }) }).last();
      if (!(await card.count())) break;
      await card.getByRole('button', { name: button, exact: true }).click();
      await settle(page);
      done.commitments += 1;
    }
  }
  for (let n = 0; ; n += 1) {
    bounded('test contacts', n);
    await open(page, '/people');
    const person = page.getByRole('button', { name: new RegExp(`^Person: .*${escapeRe(RUN)}`) }).first();
    if (!(await person.count())) break;
    await person.click();
    await settle(page);
    await page.getByRole('button', { name: 'Forget this person' }).click();
    await settle(page);
    done.people += 1;
  }
  return done;
}

/** The fields of a message worth grading. */
function pick(m) {
  const v = m.verification;
  return {
    role: m.role,
    at: m.created_at,
    seen_ms: m.seen,
    body: m.body,
    verification: v
      ? {
          passed: v.passed,
          confidence: v.confidence,
          stakes: v.stakes,
          levels: v.levels.map((l) => `${l.level}:${l.passed ? 'ok' : 'fail'}${l.problems.length ? ` (${l.problems.join('; ')})` : ''}`),
          sources: [...new Set(v.claims.flatMap((c) => c.sources.map((s) => s.kind ?? 'unknown')))],
          claims: v.claims.length,
        }
      : null,
  };
}

/**
 * Wait on a task page until its result is in: a verified message, or no new
 * message for QUIET_MS after the first one. Confirms a plan's "Go ahead".
 */
async function waitForResult(page, current, row) {
  const start = Date.now();
  let count = -1;
  let changed = Date.now();
  while (Date.now() - start < RESULT_MS) {
    const go = page.getByRole('button', { name: /^Go ahead, up to / });
    if (await go.count()) {
      row.plan = await go.first().getAttribute('aria-label');
      await go.first().click();
      changed = Date.now();
    }
    const now = current();
    if (now.length !== count) {
      count = now.length;
      changed = Date.now();
    }
    if (now.some((m) => m.verification)) return now;
    if (count > 0 && Date.now() - changed > QUIET_MS) return now;
    await page.waitForTimeout(3000);
  }
  return null;
}

/** The task page's panels: plan, suggestions, held items, web pages. */
async function panels(page) {
  const out = {};
  for (const [name, loc] of [
    ['suggestions', page.getByLabel('Suggestions', { exact: true })],
    ['waiting', page.getByText('Waiting for you')],
    ['held', page.getByText(/^Held back/)],
  ]) {
    if (await loc.count()) out[name] = (await loc.first().evaluate((e) => (e.closest('[aria-label]') ?? e.parentElement).innerText)).slice(0, 1500);
  }
  return out;
}

function writeAnswers(suite, answers) {
  mkdirSync(STATE, { recursive: true });
  writeFileSync(join(STATE, `${suite}-answers.json`), JSON.stringify(answers, null, 2));
}
