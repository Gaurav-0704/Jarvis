import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import type { ReactElement } from 'react';
import { AppState, Platform } from 'react-native';

import type { ActivityEntry, ApiClient, Approval, CalendarEvent, Decision, Me, Task } from '@/api/client';
import { ApprovalCard, NOT_YET } from '@/approvals/ApprovalCard';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { groupByDay } from '@/calendar';
import { PULL_DISTANCE } from '@/refresh/usePullToRefresh';
import { actionLabel } from '@/format';

import ActivityScreen from '../app/(tabs)/activity';
import ApprovalsScreen from '../app/(tabs)/approvals';
import CalendarScreen, { emptyBody } from '../app/(tabs)/calendar';
import DecisionsScreen from '../app/(tabs)/decisions';
import TasksScreen from '../app/(tabs)/tasks';

jest.mock('expo-router', () => ({ useRouter: () => ({ push: jest.fn() }), useLocalSearchParams: () => ({}) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

async function mount(ui: ReactElement, api: Partial<ApiClient>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined), ...api } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

const approval = (over: Partial<Approval> = {}): Approval => ({
  id: 'a1',
  task_id: null,
  action: 'email.draft',
  target: 'to:alex@example.com',
  summary: 'Reply to Alex about Friday',
  risk: 'medium',
  status: 'pending',
  created_at: '2026-11-22T10:00:00Z',
  expires_at: null,
  decided_at: null,
  ...over,
});

describe('Approvals', () => {
  it('shows what, where and risk, with Approve/Reject disabled and explained', async () => {
    await render(<ApprovalCard approval={approval()} />);
    expect(screen.getByText('Reply to Alex about Friday')).toBeTruthy();
    expect(screen.getByText('Action: email.draft')).toBeTruthy();
    expect(screen.getByText('Target: to:alex@example.com')).toBeTruthy();
    expect(screen.getByText('Medium risk')).toBeTruthy(); // a word, never colour alone
    // Each button names the request it acts on (#376), not just "Approve".
    for (const name of ['Approve: Reply to Alex about Friday', 'Reject: Reply to Alex about Friday']) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.getByText(NOT_YET)).toBeTruthy();
  });

  it('shows no controls for a decided approval', async () => {
    await render(<ApprovalCard approval={approval({ status: 'rejected' })} />);
    expect(screen.queryByRole('button', { name: /^Approve: / })).toBeNull();
  });

  it('lists approvals from the API, with an empty state', async () => {
    await mount(<ApprovalsScreen />, { approvals: jest.fn(async () => ({ items: [], next_cursor: null })) });
    await waitFor(() => expect(screen.getByText('Nothing waiting for approval')).toBeTruthy());
  });
});

describe('Tasks', () => {
  const task = (id: string, title: string, status: Task['status'] = 'open'): Task => ({
    id,
    title,
    status,
    created_at: '2026-11-22T10:00:00Z',
    updated_at: '2026-11-22T10:00:00Z',
  });

  it('lists open tasks, creates one, and filters', async () => {
    const tasks = jest.fn(async (opts?: { status?: string }) => ({
      items: opts?.status === 'done' ? [task('t2', 'Filed taxes', 'done')] : [task('t1', 'Buy gift')],
      next_cursor: null,
    }));
    const createTask = jest.fn(async (title: string) => task('t3', title));
    await mount(<TasksScreen />, { tasks, createTask } as Partial<ApiClient>);
    await waitFor(() => expect(screen.getByText('Buy gift')).toBeTruthy());
    expect(tasks).toHaveBeenCalledWith({ status: 'open', cursor: null });

    // One field (Phase 12 D12): filing by default, "Just a task" for a plain title.
    await act(async () => {
      fireEvent(screen.getByLabelText('Just a task'), 'valueChange', true);
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('New task'), ' Call the plumber ');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Add task' }));
    });
    expect(createTask).toHaveBeenCalledWith('Call the plumber');
    expect(screen.getByText('Call the plumber')).toBeTruthy();

    await act(async () => {
      fireEvent.press(screen.getByRole('tab', { name: 'Done' }));
    });
    await waitFor(() => expect(screen.getByText('Filed taxes')).toBeTruthy());
  });
});

describe('Decision Log and Activity', () => {
  it('shows reasoning and provenance', async () => {
    const d: Decision = {
      id: 'd1',
      title: 'Declined the Tuesday meeting',
      reasoning: 'Clashes with the dentist.',
      source_ref: 'msg:abc',
      approval_id: null,
      created_at: '2026-11-22T10:00:00Z',
    };
    await mount(<DecisionsScreen />, { decisions: jest.fn(async () => ({ items: [d], next_cursor: null })) });
    await waitFor(() => expect(screen.getByText('Clashes with the dentist.')).toBeTruthy());
    expect(screen.getByText(/source: msg:abc/)).toBeTruthy();
  });

  it('shows audit entries and pages by sequence number', async () => {
    const e: ActivityEntry = {
      seq: 7,
      ts: '2026-11-22T10:00:00Z',
      actor: 'user:u',
      action: 'task.create',
      target: 'task:t1',
      details: {},
    };
    const activity = jest.fn(async () => ({ items: [e], next_cursor: null }));
    await mount(<ActivityScreen />, { activity });
    await waitFor(() => expect(screen.getByText('Task create')).toBeTruthy());
    expect(activity).toHaveBeenCalledWith(null);
    expect(actionLabel('chat.message')).toBe('Chat message');
  });

  it('names who did it, with the actor id on tap (#374)', async () => {
    const entry = (seq: number, actor: string): ActivityEntry => ({
      seq,
      ts: '2026-11-22T10:00:00Z',
      actor,
      action: `step.${seq}`,
      target: 'x',
      details: {},
    });
    const items = [
      entry(1, 'user:u'),
      entry(2, 'agent:router'),
      entry(3, 'agent:life_admin'),
      entry(4, 'agent:personal_ceo'),
      entry(5, 'system:gmail_sync'),
      entry(6, 'user:someone-else'),
      entry(7, 'system'),
      entry(8, 'executor'),
      entry(9, 'robot:x'),
    ];
    await mount(<ActivityScreen />, { activity: jest.fn(async () => ({ items, next_cursor: null })) });
    await waitFor(() => expect(screen.getByLabelText('Step 1 by You')).toBeTruthy());
    expect(screen.getByLabelText('Step 2 by Friday')).toBeTruthy(); // the assistant's name, a setting
    expect(screen.getByLabelText('Step 3 by Life admin')).toBeTruthy();
    expect(screen.getByLabelText('Step 4 by Personal CEO')).toBeTruthy();
    expect(screen.getByLabelText('Step 5 by System: Gmail sync')).toBeTruthy();
    expect(screen.getByLabelText('Step 6 by Another user')).toBeTruthy();
    expect(screen.getByLabelText('Step 7 by System')).toBeTruthy();
    expect(screen.getByLabelText('Step 8 by Executor')).toBeTruthy();
    expect(screen.getByLabelText('Step 9 by robot:x')).toBeTruthy(); // unknown: shown as stored
    expect(screen.queryByText(/user:u/)).toBeNull(); // no raw id until asked
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Step 1 by You'));
    });
    expect(screen.getByText('Actor id: user:u')).toBeTruthy();
    const card = screen.getByLabelText('Step 1 by You, id user:u');
    expect(card.props.accessibilityState).toEqual({ expanded: true });
    await act(async () => {
      fireEvent.press(card);
    });
    expect(screen.queryByText('Actor id: user:u')).toBeNull(); // a second tap hides it
  });
});

describe('Calendar', () => {
  const ev = (id: string, starts: string): CalendarEvent => ({
    id,
    title: id,
    starts_at: starts,
    ends_at: starts,
    location: null,
    status: 'proposed',
    source_ref: null,
  });

  it('groups events by local day in order', () => {
    const sections = groupByDay([
      ev('a', '2026-11-23T09:00:00'),
      ev('b', '2026-11-23T15:00:00'),
      ev('c', '2026-11-24T09:00:00'),
    ]);
    expect(sections.map((s) => s.data.map((e) => e.id))).toEqual([['a', 'b'], ['c']]);
  });

  it('asks for a two-week window and shows an empty state', async () => {
    const calendarEvents = jest.fn(async () => [] as CalendarEvent[]);
    await mount(<CalendarScreen />, { calendarEvents });
    await waitFor(() => expect(screen.getByText('Nothing in the next two weeks')).toBeTruthy());
    const [start, end] = calendarEvents.mock.calls[0] as unknown as [Date, Date];
    expect(Math.round((end.getTime() - start.getTime()) / 86_400_000)).toBe(14);
  });

  const os = Platform.OS;
  beforeEach(() => {
    Platform.OS = 'web'; // the switches are in the web app's Settings
  });
  afterEach(() => {
    Platform.OS = os;
  });
  const status = (over: object) => ({ connected: true, status: 'active', calendar_enabled: false, ...over });
  const calendar = (googleStatus: jest.Mock) =>
    mount(<CalendarScreen />, { calendarEvents: jest.fn(async () => []), googleStatus } as unknown as Partial<ApiClient>);

  it.each([
    [{ calendar_enabled: true }, 'Events you approve for the assistant’s calendar appear here.'],
    [{}, 'Calendar access is off. To see its events here, turn on the assistant’s calendar in Settings › Connections, under Gmail.'],
    [{ connected: false, status: null }, 'Google isn’t connected. Connect Gmail in Settings › Connections, under Gmail, then turn on the assistant’s calendar.'],
    // The stored scope still says calendar, but Google no longer accepts it.
    [{ status: 'needs_reconnect', calendar_enabled: true }, 'Google no longer accepts the connection. Disconnect and connect again in Settings › Connections, under Gmail.'],
  ])('the empty state follows the calendar state (%o, #375)', async (over, body) => {
    await calendar(jest.fn(async () => status(over)));
    expect(await screen.findByText(body)).toBeTruthy();
    expect(screen.queryByText(/once calendar access is connected/)).toBeNull();
  });

  it('claims nothing while the status loads or when it can’t be read (#375)', async () => {
    let fail: (e: Error) => void = () => undefined;
    await calendar(jest.fn(() => new Promise((_resolve, reject) => (fail = reject))));
    const neutral = 'Events on the assistant’s calendar appear here.';
    expect(await screen.findByText(neutral)).toBeTruthy(); // still loading
    await act(async () => fail(new Error('offline')));
    expect(screen.getByText(neutral)).toBeTruthy();
    expect(screen.queryByText(/approve|is off|isn’t connected/)).toBeNull();
  });

  it('on native, points to the web app, where the switches are (#375)', () => {
    expect(emptyBody('off', false)).toBe(
      'Calendar access is off. To see its events here, turn on the assistant’s calendar in the web app, under Settings › Connections › Gmail.',
    );
    expect(emptyBody('not_connected', false)).toMatch(/^Google isn’t connected. Connect Gmail in the web app/);
  });

  it('an empty agenda can be pulled to re-check the calendar access (#582)', async () => {
    const googleStatus = jest
      .fn()
      .mockResolvedValueOnce(status({}))
      .mockResolvedValue(status({ calendar_enabled: true }));
    await calendar(googleStatus);
    const off = await screen.findByText(/Calendar access is off/);
    let list = off.parent;
    while (list && !list.props.onTouchEnd) list = list.parent;
    if (!list) throw new Error('the empty agenda is not pullable');
    const at = (pageY: number) => ({ nativeEvent: { pageY, touches: [{ pageY }] } });
    await fireEvent(list, 'touchStart', at(0));
    await fireEvent(list, 'touchMove', at(PULL_DISTANCE + 5));
    await act(async () => {
      await fireEvent(list, 'touchEnd');
    });
    expect(googleStatus).toHaveBeenCalledTimes(2);
    expect(await screen.findByText('Events you approve for the assistant’s calendar appear here.')).toBeTruthy();
  });

  it('a pull re-reads the calendar access as well as the events (#582)', async () => {
    const googleStatus = jest
      .fn()
      .mockResolvedValueOnce(status({}))
      .mockResolvedValue(status({ calendar_enabled: true }));
    const calendarEvents = jest
      .fn()
      .mockResolvedValueOnce([ev('a', '2099-01-01T09:00:00')])
      .mockResolvedValue([]);
    await mount(<CalendarScreen />, { calendarEvents, googleStatus } as unknown as Partial<ApiClient>);
    await screen.findByText('a');
    // The web pull: a touch dragged down from the top of the agenda.
    let list = screen.getByText('a').parent;
    while (list && !list.props.onTouchEnd) list = list.parent;
    if (!list) throw new Error('no pullable list');
    const at = (pageY: number) => ({ nativeEvent: { pageY, touches: [{ pageY }] } });
    await fireEvent(list, 'touchStart', at(0));
    await fireEvent(list, 'touchMove', at(PULL_DISTANCE + 5));
    await act(async () => {
      await fireEvent(list, 'touchEnd');
    });
    expect(googleStatus).toHaveBeenCalledTimes(2);
    expect(calendarEvents).toHaveBeenCalledTimes(2);
    // The emptied agenda now says what the fresh status says, not the old one.
    expect(await screen.findByText('Events you approve for the assistant’s calendar appear here.')).toBeTruthy();
  });

  it('re-reads the calendar state when the app comes back, after the switch changed in Settings (#375)', async () => {
    const listeners: ((s: string) => void)[] = [];
    const spy = jest.spyOn(AppState, 'addEventListener').mockImplementation(((_: string, fn: (s: string) => void) => {
      listeners.push(fn);
      return { remove: () => undefined };
    }) as never);
    try {
      const googleStatus = jest
        .fn()
        .mockResolvedValueOnce(status({}))
        .mockResolvedValue(status({ calendar_enabled: true }));
      await calendar(googleStatus);
      expect(await screen.findByText(/Calendar access is off/)).toBeTruthy();
      await act(async () => {
        listeners.forEach((fn) => fn('active'));
      });
      expect(await screen.findByText('Events you approve for the assistant’s calendar appear here.')).toBeTruthy();
    } finally {
      spy.mockRestore();
    }
  });
});
