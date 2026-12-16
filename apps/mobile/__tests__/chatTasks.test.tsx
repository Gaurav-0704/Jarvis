// Phase 12 slice 4: chat is where the owner talks to the assistant. A task
// a message starts shows its plan, live progress and its answer in the chat;
// a turn that ends without a usable answer offers the next step; the daily
// checklist is pinned; Tasks has one capture field and a Commitments segment.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import type { ApiClient, Me, Message, Task, TaskTurn, Verification } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { nextStep, readProgress, REPLY_NOT_VERIFIED } from '@/chat/taskProgress';
import { NOT_CHECKED } from '@/chat/VerificationBadge';
import { TASK_POLL_MS } from '@/chat/TaskCard';
import { Thread } from '@/chat/Thread';
import { previewLine, TODAY_TITLE, TodayRow } from '@/chat/TodayRow';

import TasksScreen from '../app/(tabs)/tasks';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }), useLocalSearchParams: () => ({}) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
let clock = 0;
const msg = (id: string, role: Message['role'], body: string, extra: Partial<Message> = {}): Message => ({
  id,
  task_id: null,
  role,
  body,
  created_at: new Date(Date.UTC(2026, 11, 15, 10, 0, clock++)).toISOString(),
  ...extra,
});
const turn = (state: TaskTurn['state'], note: string | null = null): TaskTurn => ({ state, note });
const VERIFIED: Verification = {
  stakes: 'routine',
  passed: true,
  confidence: 'high',
  levels: [{ level: 'L0', passed: true, problems: [], flags: [] }],
  claims: [{ ref: 'C1', sources: [{ ref: 'message:m1', kind: 'message', link: '/task/t1', created_at: null }] }],
};
const task = (id: string, title: string): Task => ({
  id,
  title,
  status: 'open',
  created_at: '2026-12-15T10:00:00Z',
  updated_at: '2026-12-15T10:00:00Z',
});

async function mount(ui: React.ReactElement, api: Partial<Record<keyof ApiClient, unknown>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    taskConfirmation: jest.fn(async () => null),
    ...api,
  } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

const chat = (
  <Thread
    threadKey="main"
    load={(a, c) => a.chatMessages(c)}
    send={(a, b) => a.sendChat(b)}
    emptyTitle="Chat with Friday"
    followTasks
  />
);

describe('reading a task thread', () => {
  const plan = msg('s1', 'system', 'Task started. Scope: Find flights to Lisbon in May.');
  it('reads the plan, the progress notes and the answers of the latest turn', () => {
    const p = readProgress(
      [
        plan,
        msg('s2', 'system', 'Asking Travel.\n\nModel budget: up to $0.20 of $5.00 left today.'),
        msg('a1', 'assistant', `Three options, all under $300.\n\n${REPLY_NOT_VERIFIED}`),
        msg('a2', 'assistant', 'Suggestions (none count until you accept them):\n- Book by Friday', {
          verification: VERIFIED,
        }),
      ],
      turn('done'),
    );
    expect(p.plan).toBe('Find flights to Lisbon in May.');
    expect(p.steps).toEqual(['Asking Travel.']);
    expect(p.answers.map((a) => [a.body, a.unverified, !!a.verification])).toEqual([
      ['Three options, all under $300.', true, false],
      ['Suggestions (none count until you accept them):\n- Book by Friday', false, true],
    ]);
    expect(nextStep(p)).toBeNull();
  });

  // #621: the CEO's hand-off ends with code's budget line. It's the plan,
  // not an answer, and the line is a quiet detail.
  const BUDGET = 'Model budget: up to $0.77 of $4.58 left today.';
  it('reads the CEO hand-off as the plan note, not an answer', () => {
    const p = readProgress(
      [
        plan,
        msg('h1', 'assistant', `I've asked Life Admin to find the bill due dates.\n\n${REPLY_NOT_VERIFIED}\n${BUDGET}`),
        msg('a1', 'assistant', 'Electricity is due Dec 20.', { verification: VERIFIED }),
      ],
      turn('done'),
    );
    expect(p.planNote).toEqual({ body: "I've asked Life Admin to find the bill due dates.", budget: BUDGET });
    expect(p.answers.map((a) => a.body)).toEqual(['Electricity is due Dec 20.']);
  });

  it('keeps the hand-off as the plan while the department still works', () => {
    const p = readProgress(
      [plan, msg('h1', 'assistant', `I've asked Life Admin.\n\n${BUDGET}`)],
      turn('working'),
    );
    expect(p.planNote?.body).toBe("I've asked Life Admin.");
    expect(p.answers).toEqual([]);
  });

  const SELF = 'Model budget: nothing more for this reply ($4.58 left today).';
  it('a CEO that answered itself keeps its answer, with the budget line as a footnote', () => {
    const p = readProgress([plan, msg('a1', 'assistant', `Your next bill is Dec 20.\n\n${SELF}`)], turn('done'));
    expect(p.planNote).toBeNull();
    expect(p.answers.map((a) => [a.body, a.budget])).toEqual([['Your next bill is Dec 20.', SELF]]);
    expect(nextStep(p)).toBeNull();
  });

  it('a CEO-only answer reads as the answer while the turn still says working: no flip (#651 review)', () => {
    const p = readProgress([plan, msg('a1', 'assistant', `Your next bill is Dec 20.\n\n${SELF}`)], turn('working'));
    expect(p.planNote).toBeNull();
    expect(p.answers.map((a) => a.body)).toEqual(['Your next bill is Dec 20.']);
  });

  it('a budget-like last line on a checked message is not split and hides nothing (#651 review)', () => {
    const forged = `Suggestions (none count until you accept them):\n- Pay the bill\n${BUDGET}`;
    const p = readProgress(
      [plan, msg('a1', 'assistant', forged, { verification: VERIFIED })],
      turn('done'),
    );
    expect(p.planNote).toBeNull();
    expect(p.answers.map((a) => [a.body, a.budget, !!a.verification])).toEqual([[forged, null, true]]);
  });

  it('a budget line on a later, unchecked item is a footnote, never the plan (#651 review)', () => {
    const p = readProgress(
      [
        plan,
        msg('h1', 'assistant', `I've asked Life Admin.\n\n${BUDGET}`),
        msg('a1', 'assistant', `Electricity is due Dec 20.\n${BUDGET}`),
      ],
      turn('done'),
    );
    expect(p.planNote?.body).toBe("I've asked Life Admin.");
    expect(p.answers.map((a) => [a.body, a.budget])).toEqual([['Electricity is due Dec 20.', BUDGET]]);
  });

  it('a "Model budget" line mid-message stays in the answer (#651 review)', () => {
    const body = `Model budget: the email says $40 a month.\nRenews on Jan 3.`;
    const p = readProgress([plan, msg('a1', 'assistant', body)], turn('done'));
    expect(p.planNote).toBeNull();
    expect(p.answers.map((a) => [a.body, a.budget])).toEqual([[body, null]]);
  });

  it('only counts what came after the owner last wrote in the task', () => {
    const p = readProgress(
      [plan, msg('a1', 'assistant', 'Old answer'), msg('u1', 'user', 'Only nonstop'), msg('s3', 'system', 'Asking Travel.')],
      turn('working'),
    );
    expect(p.plan).toBe('Find flights to Lisbon in May.');
    expect(p.answers).toEqual([]);
    expect(p.steps).toEqual(['Asking Travel.']);
  });

  it('turns a stop, a failure and a held-back-only turn into a next step', () => {
    const stopped = 'The Personal CEO couldn\u2019t get a usable answer for this task. Try adding detail and posting again.';
    const p = readProgress([plan, msg('n1', 'system', stopped)], turn('stopped', stopped));
    expect(p.steps).toEqual([]); // the note is the next step, not a progress line
    expect(nextStep(p)).toBe(stopped);
    expect(nextStep(readProgress([plan], turn('failed')))).toMatch(/didn’t finish/);
    const held = readProgress(
      [plan, msg('a1', 'assistant', '4 suggestions outside what you asked for were held back and not saved.')],
      turn('done'),
    );
    expect(held.heldBack).toBe(4);
    expect(nextStep(held)).toMatch(/^4 suggestions went beyond what you asked, so they were held back/);
    expect(nextStep(readProgress([plan], turn('done')))).toMatch(/No answer came back/);
  });
});

describe('a task started from chat', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('shows thinking at once, then the plan and progress, then the answer in the chat', async () => {
    let answerSend: (v: unknown) => void = () => undefined;
    const started = msg('u1', 'user', 'Find flights to Lisbon', { started_task: 't1' });
    const ack = msg('a0', 'assistant', 'On it: I started a task for the flights.');
    const sendChat = jest.fn(() => new Promise((r) => (answerSend = r)));
    const thread: Message[] = [msg('s1', 'system', 'Task started. Scope: Flights to Lisbon in May.', { task_id: 't1' })];
    const states: TaskTurn[] = [turn('working')];
    await mount(chat, {
      chatMessages: jest.fn(async () => ({ items: [], next_cursor: null })),
      sendChat,
      taskTurn: jest.fn(async () => states[states.length - 1]),
      taskMessages: jest.fn(async () => ({ items: [...thread].reverse(), next_cursor: null })),
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Message'), 'Find flights to Lisbon');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send' }));
    });
    // While the router answers (a few seconds), the owner sees it's working.
    expect(screen.getByText('Friday is thinking…')).toBeTruthy();
    expect(screen.getByText('Find flights to Lisbon')).toBeTruthy();

    await act(async () => answerSend({ messages: [started, ack] }));
    expect(screen.queryByText('Friday is thinking…')).toBeNull();
    expect(screen.getByText('On it: I started a task for the flights.')).toBeTruthy();
    await waitFor(() => expect(screen.getByText('Working on it')).toBeTruthy());
    expect(screen.getByText(/Plan: Flights to Lisbon in May./)).toBeTruthy();
    expect(screen.getByText('● Starting…')).toBeTruthy();

    thread.push(msg('s2', 'system', 'Asking Travel.\n\nModel budget: up to $0.20 left.', { task_id: 't1' }));
    await act(async () => jest.advanceTimersByTime(TASK_POLL_MS));
    await waitFor(() => expect(screen.getByText('● Asking Travel.')).toBeTruthy());

    thread.push(
      msg(
        'h1',
        'assistant',
        `I've asked Travel to compare fares.\n\n${REPLY_NOT_VERIFIED}\nModel budget: up to $0.20 of $5.00 left today.`,
        { task_id: 't1' },
      ),
      msg('a1', 'assistant', `TAP direct, May 12, $240.\n\n${REPLY_NOT_VERIFIED}`, { task_id: 't1' }),
      msg('a2', 'assistant', 'Suggestions (none count until you accept them):\n- Book by Friday', {
        task_id: 't1',
        verification: VERIFIED,
      }),
    );
    states.push(turn('done'));
    await act(async () => jest.advanceTimersByTime(TASK_POLL_MS));
    await waitFor(() => expect(screen.getByText('TAP direct, May 12, $240.')).toBeTruthy());
    expect(screen.getByText('Done')).toBeTruthy();
    // The hand-off is the plan, quiet, with its budget line; only the real
    // answer carries a chip (#621).
    expect(screen.getByText("I've asked Travel to compare fares.")).toBeTruthy();
    expect(screen.getByText('Model budget: up to $0.20 of $5.00 left today.')).toBeTruthy();
    expect(screen.getAllByText(NOT_CHECKED)).toHaveLength(1);
    expect(screen.getByText('Verified (L0), high confidence')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Show sources (1)' })).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Review suggestions' }));
    });
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/task/[id]', params: { id: 't1', focus: 'suggestions' } });
  });

  it('a CEO-only answer carries the neutral "Not checked" chip and its budget footnote (#651 review)', async () => {
    const SELF = 'Model budget: nothing more for this reply ($4.58 left today).';
    await mount(chat, {
      chatMessages: jest.fn(async () => ({
        items: [msg('u1', 'user', 'When is my next bill?', { started_task: 't3' })],
        next_cursor: null,
      })),
      taskTurn: jest.fn(async () => turn('done')),
      taskMessages: jest.fn(async () => ({
        items: [
          msg('a1', 'assistant', `Your next bill is Dec 20.\n\n${SELF}`, { task_id: 't3' }),
          msg('s1', 'system', 'Task started. Scope: The next bill.', { task_id: 't3' }),
        ],
        next_cursor: null,
      })),
    });
    await waitFor(() => expect(screen.getByText('Your next bill is Dec 20.')).toBeTruthy());
    expect(screen.getByText(NOT_CHECKED)).toBeTruthy();
    expect(screen.getByText(SELF)).toBeTruthy();
  });

  it('offers a next step when there is no usable answer, and adds detail to the task from chat', async () => {
    const note = 'The Personal CEO couldn\u2019t get a usable answer for this task. Try adding detail and posting again.';
    const items = [
      msg('a0', 'assistant', 'Starting a task for the course price.'),
      msg('u1', 'user', 'How much is the course?', { started_task: 't2' }),
    ];
    const thread: Message[] = [
      msg('s1', 'system', 'Task started. Scope: The course price.'),
      msg('n1', 'system', note),
    ];
    // The server's turn keeps describing the stopped run until a newer one
    // shows up; the card must not stop at the old note.
    let current: TaskTurn = turn('stopped', note);
    const sendTaskMessage = jest.fn(async (_id: string, body: string) => {
      thread.push(msg('u2', 'user', body, { task_id: 't2' }));
      return { messages: [] };
    });
    const sendChat = jest.fn();
    await mount(chat, {
      chatMessages: jest.fn(async () => ({ items, next_cursor: null })),
      sendChat,
      sendTaskMessage,
      taskTurn: jest.fn(async () => current),
      taskMessages: jest.fn(async () => ({ items: [...thread].reverse(), next_cursor: null })),
    });
    await waitFor(() => expect(screen.getByText(note)).toBeTruthy());
    expect(screen.getByText('Needs a next step')).toBeTruthy();
    expect(screen.getByRole('alert')).toHaveTextContent(note);

    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Add detail' }));
    });
    expect(screen.getByText(/Adding detail to this task/)).toBeTruthy();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Message'), 'The Coursera ML course, monthly plan');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send' }));
    });
    expect(sendTaskMessage).toHaveBeenCalledWith('t2', 'The Coursera ML course, monthly plan');
    expect(sendChat).not.toHaveBeenCalled();
    expect(screen.queryByText(/Adding detail to this task/)).toBeNull();
    // Still the old stopped turn on the server: the card follows the new one.
    await waitFor(() => expect(screen.getByText('Working on it')).toBeTruthy());
    expect(screen.queryByText(note)).toBeNull();
    expect(screen.getByText(/You added: The Coursera ML course, monthly plan/)).toBeTruthy();

    thread.push(msg('a9', 'assistant', 'The monthly plan is 9.', { task_id: 't2' }));
    current = turn('done');
    await act(async () => jest.advanceTimersByTime(TASK_POLL_MS));
    await waitFor(() => expect(screen.getByText('The monthly plan is 9.')).toBeTruthy());
    expect(screen.getByText('Done')).toBeTruthy();
  });

  it('reads a router-only reply in the task as that turn, not the older stop', () => {
    const note = 'Something went wrong while working on this task. Try posting again.';
    const p = readProgress(
      [
        msg('n1', 'system', note),
        msg('u2', 'user', 'thanks'),
        msg('a3', 'assistant', 'You are welcome.'),
      ],
      turn('failed', note),
    );
    expect(p.state).toBe('done');
    expect(p.note).toBeNull();
    expect(nextStep(p)).toBeNull();
    const paused = readProgress(
      [msg('n1', 'system', note), msg('u2', 'user', 'again'), msg('n2', 'system', 'The assistant is paused.')],
      turn('failed', note),
    );
    expect([paused.state, paused.note]).toEqual(['stopped', 'The assistant is paused.']);
  });

  it('says when it can\u2019t load a task, backs off, then stops and offers to check again', async () => {
    const taskTurn = jest.fn(async () => Promise.reject(new Error('offline')));
    await mount(chat, {
      chatMessages: jest.fn(async () => ({
        items: [msg('a0', 'assistant', 'Starting.'), msg('u1', 'user', 'Plan my week', { started_task: 't5' })],
        next_cursor: null,
      })),
      taskTurn,
      taskMessages: jest.fn(async () => ({ items: [], next_cursor: null })),
    });
    await waitFor(() => expect(screen.getByText('Couldn\u2019t check on this task')).toBeTruthy());
    expect(screen.queryByText('Working on it')).toBeNull();
    for (let i = 0; i < 6; i++) await act(async () => jest.advanceTimersByTime(30_000));
    expect(taskTurn).toHaveBeenCalledTimes(5);
    await act(async () => jest.advanceTimersByTime(120_000));
    expect(taskTurn).toHaveBeenCalledTimes(5); // stopped
    expect(screen.getByText(/Check again, or open the task/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Check again' }));
    });
    expect(taskTurn).toHaveBeenCalledTimes(6);
  });

  it('cancels adding detail, and keeps the text when the send fails', async () => {
    const items = [
      msg('a0', 'assistant', 'Starting.'),
      msg('u1', 'user', 'Pay the bills', { started_task: 't3' }),
    ];
    await mount(chat, {
      chatMessages: jest.fn(async () => ({ items, next_cursor: null })),
      sendChat: jest.fn(async () => Promise.reject(new Error('offline'))),
      taskTurn: jest.fn(async () => turn('done')),
      taskMessages: jest.fn(async () => ({
        items: [msg('a1', 'assistant', '4 suggestions outside what you asked for were held back and not saved.')],
        next_cursor: null,
      })),
    });
    await waitFor(() => expect(screen.getByText(/went beyond what you asked/)).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Review held items' }));
    });
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/task/[id]', params: { id: 't3' } });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Add detail' }));
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Cancel adding detail' }));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Message'), 'hello');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send' }));
    });
    expect(screen.getByLabelText('Message').props.value).toBe('hello');
    expect(screen.getAllByRole('alert').some((a) => /Couldn/.test(String(a.props.children)))).toBe(true);
  });
});

describe('the daily checklist is pinned', () => {
  it('shows the newest post and opens the Daily thread', async () => {
    await mount(<TodayRow />, {
      dailyTask: jest.fn(async () => task('d1', 'Daily')),
      taskMessages: jest.fn(async () => ({
        items: [msg('b1', 'assistant', 'Good morning. 3 things today:\n- Pay the electric bill')],
        next_cursor: null,
      })),
    });
    await waitFor(() => expect(screen.getByText(TODAY_TITLE)).toBeTruthy());
    expect(screen.getByText('Good morning. 3 things today:')).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: `${TODAY_TITLE}, Good morning. 3 things today:` }));
    });
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/task/[id]', params: { id: 'd1' } });
  });

  it('shows nothing before the first checklist, or when it can’t load', async () => {
    await mount(<TodayRow />, { dailyTask: jest.fn(async () => null) });
    expect(screen.queryByText(TODAY_TITLE)).toBeNull();
    await mount(<TodayRow />, { dailyTask: jest.fn(async () => Promise.reject(new Error('x'))) });
    expect(screen.queryByText(TODAY_TITLE)).toBeNull();
  });

  it('shortens a long first line', () => {
    expect(previewLine('\n\n' + 'a'.repeat(200))).toHaveLength(120);
    expect(previewLine('one\ntwo')).toBe('one');
  });
});

describe('Tasks', () => {
  it('shows Commitments as a segment', async () => {
    const commitments = jest.fn(async () => ({ items: [], next_cursor: null }));
    await mount(<TasksScreen />, {
      tasks: jest.fn(async () => ({ items: [task('t1', 'Buy gift')], next_cursor: null })),
      dailyTask: jest.fn(async () => null),
      commitments,
    });
    await waitFor(() => expect(screen.getByText('Buy gift')).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('tab', { name: 'Commitments' }));
    });
    await waitFor(() => expect(commitments).toHaveBeenCalledWith({ status: 'suggested', cursor: null }));
    expect(screen.queryByLabelText('Quick capture')).toBeNull();
    expect(screen.getByRole('tab', { name: 'Commitments' })).toBeSelected();
  });
});
