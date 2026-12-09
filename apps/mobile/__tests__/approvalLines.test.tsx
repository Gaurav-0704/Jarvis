/**
 * An approval card shows everything the action does (#450, OpenClaw
 * GHSA-xww8-gqvh-92x9 family: an approval display that hid part of what it
 * authorised). Every action kind the core defines has its own lines, and a
 * message to another assistant is shown in full.
 */
import { readFileSync } from 'fs';
import { join } from 'path';

import { payloadLines } from '@/approvals/ApprovalCard';

const ACTIONS_PY = join(
  __dirname,
  '..',
  '..',
  '..',
  'services',
  'core',
  'src',
  'jarvis_core',
  'actions.py',
);

/** The action kinds in the core's KINDS table, read from its source. */
function coreKinds(): string[] {
  const source = readFileSync(ACTIONS_PY, 'utf8');
  const kinds = [...source.matchAll(/^ {4}"([a-z_.]+)": ActionKind\(/gm)].map((m) => m[1] ?? "");
  return kinds;
}

const card = (action: string, payload: Record<string, unknown>) =>
  payloadLines({ action, payload } as never);

describe('approval card lines', () => {
  it('reads the core kinds (control)', () => {
    expect(coreKinds()).toEqual(expect.arrayContaining(['email.draft.create', 'federation.message']));
    expect(coreKinds().length).toBeGreaterThanOrEqual(12);
  });

  it.each(coreKinds())('%s has its own lines on the card', (action) => {
    expect(card(action, {}).filter((l) => l.trim()).length).toBeGreaterThan(0);
  });

  it('shows a message to another assistant in full', () => {
    const text = `${'word '.repeat(799)}END`; // 3,998 characters, near the cap
    const lines = card('federation.message', { peer_id: 'p', text });
    expect(lines).toContain(text);
    expect(lines.join('\n')).toMatch(/END$/);
  });

  it('never shows the invite, which is a credential', () => {
    const invite = 'jarvis-invite:abc123SECRET';
    const lines = card('federation.pair', { invite, level: 'partner', name: 'Ann' });
    expect(lines.join('\n')).not.toContain('SECRET');
    expect(lines).toContain('Level: partner');
    expect(lines).toContain('Your name for it: Ann');
  });

  it('names the level being granted on acceptance', () => {
    expect(card('federation.accept', { peer_id: 'p', level: 'friend', name: null })).toEqual(
      expect.arrayContaining(['Level: friend', 'Your name for it: (none)']),
    );
  });
});

describe('free/busy approvals (Phase 10 slice 4c)', () => {
  it('the standing rule shows the window, the hours, the cap and what is never shared', () => {
    const lines = card('federation.freebusy_answer', {
      peer_id: 'p1',
      days: 14,
      day_start: 480,
      day_end: 1230,
      max_per_day: 5,
    }).join('\n');
    expect(lines).toMatch(/next 14 days/);
    expect(lines).toMatch(/08:00-20:30/);
    expect(lines).toMatch(/At most 5 answers a day/);
    expect(lines).toMatch(/No titles, places or attendees/);
  });

  it('a query says nothing of the owner is sent', () => {
    expect(card('federation.freebusy_query', { peer_id: 'p1' }).join('\n')).toMatch(
      /Nothing of yours is sent/,
    );
  });
});

describe('meeting approvals (Phase 10 slice 4d)', () => {
  const hold = {
    peer_id: 'p1',
    title: 'Meeting with Bob',
    start: '2026-12-10T09:00:00Z',
    end: '2026-12-10T10:00:00Z',
    time_zone: 'UTC',
  };

  it('a request says only the times are sent, and shows the hold it covers', () => {
    const lines = card('federation.meeting_request', hold).join('\n');
    expect(lines).toMatch(/Only the times are sent/);
    expect(lines).toMatch(/"Meeting with Bob" on your assistant's calendar/);
    expect(lines).toMatch(/No guests are invited and Google sends no invitation/);
  });

  it('an accept shows the hold, then the reply', () => {
    const lines = card('federation.meeting_accept', { ...hold, meeting_id: 'm1' }).join('\n');
    expect(lines).toMatch(/"Meeting with Bob" on your assistant's calendar/);
    expect(lines).toMatch(/Then tells their assistant yes/);
    expect(lines).toMatch(/No guests are invited/);
  });

  it('a decline sends nothing else', () => {
    expect(card('federation.meeting_decline', { meeting_id: 'm1', peer_id: 'p1' }).join('\n')).toMatch(
      /Nothing else is sent/,
    );
  });
});
