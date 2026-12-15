/**
 * The click-through on staging (#74): "Remind me to call niha on Friday about
 * the project" produced a reminder in the thread that nothing could accept.
 * These tests follow the flow: the task thread offers the stored suggestion,
 * Accept moves it, and it shows in the Commitments tab as an open reminder.
 * (That it reaches the checklist and brief is tested in the core:
 * test_a_reminder_from_chat_is_accepted_in_its_thread_and_reaches_the_checklist.)
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import type { ApiClient, Commitment, Me, Message, TaskSuggestions } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { MORE_GROUPS, MORE_TABS, TABS } from '@/navigation';

import CommitmentsScreen, { promiseLine } from '../app/(tabs)/commitments';
import MoreScreen from '../app/(tabs)/more';
import TasksScreen, { CAPTURE_HELP, PLAIN_TASK_HELP } from '../app/(tabs)/tasks';
import TaskScreen from '../app/task/[id]';
import { REVIEW_HINT, Suggestions } from '@/tasks/Suggestions';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, back: jest.fn(), canGoBack: () => true }),
  useLocalSearchParams: () => ({ id: 't1' }),
  Stack: { Screen: () => null },
}));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...api,
  } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

async function press(label: string) {
  await act(async () => {
    fireEvent.press(screen.getByLabelText(label));
  });
}

const reminder = (over: Partial<Commitment> = {}): Commitment => ({
  id: 'c9',
  who: 'niha',
  what: 'Call about the project',
  due: '2026-11-27',
  direction: 'self',
  status: 'suggested',
  source_ref: 'message:m1',
  source: { ref: 'message:m1', kind: 'message', link: '/chat#message-m1', created_at: null },
  possible_duplicate_of: null,
  person_id: 'p9',
  task_id: 't1',
  created_at: '2026-11-25T22:57:59Z',
  completed_at: null,
  ...over,
});

const THREAD: Message[] = [
  {
    id: 'm3',
    task_id: 't1',
    role: 'assistant',
    body:
      'Suggestions (none count until you accept them):\n' +
      '- Reminder: Call about the project (niha) (by 2026-11-27)\n' +
      '- Date: Birthday (Mom) (on 05-07)',
    created_at: '2026-11-25T22:57:59Z',
  },
];

function suggestions(status: Commitment['status'], fact: 'suggested' | 'accepted'): TaskSuggestions {
  return {
    commitments: [reminder({ status })],
    facts: [
      {
        id: 'f1',
        person_id: 'p2',
        person_name: 'Mom',
        kind: 'date',
        text: 'Birthday',
        month: 5,
        day: 7,
        year: null,
        status: fact,
        source: null,
        possible_duplicate_of: null,
      },
    ],
  };
}

beforeEach(() => mockPush.mockClear());

describe('accepting a suggestion from its thread (#74)', () => {
  it('goes from the thread to an open reminder in Commitments', async () => {
    let state: Commitment['status'] = 'suggested';
    const moveCommitment = jest.fn(async (_id: string, action: string) => {
      state = action === 'accept' ? 'open' : 'dismissed';
      return reminder({ status: state });
    });
    const api = {
      task: jest.fn(async () => ({
        id: 't1',
        title: 'Call Niha',
        status: 'open',
        created_at: '',
        updated_at: '',
      })),
      taskMessages: jest.fn(async () => ({ items: THREAD, next_cursor: null })),
      heldItems: jest.fn(async () => []),
      taskSuggestions: jest.fn(async () => suggestions(state, 'suggested')),
      moveCommitment,
      moveFact: jest.fn(),
    };
    await mount(<TaskScreen />, api);

    // The thread shows the text, and the panel beside it offers the record.
    await waitFor(() => expect(screen.getByText('Suggestions (2 to decide)')).toBeTruthy());
    expect(screen.getByText('Reminder about niha, due 2026-11-27')).toBeTruthy();
    expect(screen.getByText('Date: Mom, 05-07')).toBeTruthy();

    await press('Accept: Call about the project');
    expect(moveCommitment).toHaveBeenCalledWith('c9', 'accept');
    await waitFor(() => expect(screen.getByText('Suggestions (1 to decide)')).toBeTruthy());
    expect(screen.getByText('accepted')).toBeTruthy();

    // The Commitments tab lists it as an open reminder.
    const commitments = jest.fn(async ({ status }: { status: string }) => ({
      items: status === 'open' ? [reminder({ status: 'open' })] : [],
      next_cursor: null,
    }));
    await mount(<CommitmentsScreen />, { commitments });
    await act(async () => {
      fireEvent.press(screen.getByText('Open'));
    });
    await waitFor(() => expect(screen.getByText('Call about the project')).toBeTruthy());
    expect(screen.getByText('Reminder about niha, due 2026-11-27')).toBeTruthy();
    expect(commitments).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'open' }));
  });

  it('accepts and dismisses facts through the fact routes', async () => {
    const moveFact = jest.fn(async () => ({}));
    await mount(<TaskScreen />, {
      task: jest.fn(async () => ({ id: 't1', title: 'T', status: 'open', created_at: '', updated_at: '' })),
      taskMessages: jest.fn(async () => ({ items: THREAD, next_cursor: null })),
      heldItems: jest.fn(async () => []),
      taskSuggestions: jest.fn(async () => suggestions('open', 'suggested')),
      moveCommitment: jest.fn(),
      moveFact,
    });
    await waitFor(() => expect(screen.getByLabelText('Dismiss: Birthday')).toBeTruthy());
    await press('Dismiss: Birthday');
    expect(moveFact).toHaveBeenCalledWith('f1', 'dismiss');
  });

  it('shows nothing when the task suggested nothing', async () => {
    await mount(<TaskScreen />, {
      task: jest.fn(async () => ({ id: 't1', title: 'T', status: 'open', created_at: '', updated_at: '' })),
      taskMessages: jest.fn(async () => ({ items: [], next_cursor: null })),
      heldItems: jest.fn(async () => []),
      taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
    });
    await waitFor(() => expect(screen.getByText('No messages on this task yet')).toBeTruthy());
    expect(screen.queryByText(/^Suggestions/)).toBeNull();
  });

  it('words a reminder as a reminder, with or without a person', () => {
    expect(promiseLine(reminder())).toBe('Reminder about niha');
    expect(promiseLine(reminder({ who: '' }))).toBe('Reminder');
    expect(promiseLine(reminder({ direction: 'by_me', who: 'Sam' }))).toBe('You promised Sam');
  });
});

describe('opened from "Review suggestions" after a capture (#78)', () => {
  it('highlights the panel and says what to do', async () => {
    await mount(<Suggestions taskId="t1" highlight />, {
      taskSuggestions: jest.fn(async () => suggestions('suggested', 'suggested')),
    });
    await waitFor(() => expect(screen.getByText(REVIEW_HINT)).toBeTruthy());
    expect(screen.getByLabelText('Accept: Call about the project')).toBeTruthy();
  });

  it('says nothing extra when nothing waits', async () => {
    await mount(<Suggestions taskId="t1" highlight />, {
      taskSuggestions: jest.fn(async () => suggestions('open', 'accepted')),
    });
    await waitFor(() => expect(screen.getByText('Suggestions')).toBeTruthy());
    expect(screen.queryByText(REVIEW_HINT)).toBeNull();
  });
});

describe('the Tasks tab says which box files a capture (#74)', () => {
  // One field since Phase 12 (D12): it files by default and says so; the
  // "Just a task" switch turns it into a plain title and the help changes.
  it('files by default and says what the Just a task switch does', async () => {
    await mount(<TasksScreen />, { tasks: jest.fn(async () => ({ items: [], next_cursor: null })) });
    expect(screen.getByLabelText('Quick capture')).toBeTruthy();
    expect(screen.getByText(CAPTURE_HELP)).toBeTruthy();
    expect(screen.queryByText(PLAIN_TASK_HELP)).toBeNull();
    expect(screen.getByRole('button', { name: 'Capture' })).toBeTruthy();
    await act(async () => {
      fireEvent(screen.getByLabelText('Just a task'), 'valueChange', true);
    });
    expect(screen.getByText(PLAIN_TASK_HELP)).toBeTruthy();
    expect(screen.getByPlaceholderText('Task title (not filed)')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Add task' })).toBeTruthy();
    expect(screen.queryByLabelText('Quick capture')).toBeNull();
  });
});

describe('More (#74)', () => {
  it('keeps four tabs plus More on phones and lists the rest in groups', async () => {
    expect(TABS.filter((t) => t.group === 'bar').map((t) => t.title)).toEqual([
      'Today',
      'Chat',
      'Approvals',
      'Tasks',
    ]);
    expect(MORE_GROUPS.map((g) => [g.title, g.tabs.map((t) => t.title)])).toEqual([
      ['Work', ['Inbox', 'Calendar', 'People', 'Drafts', 'Engineering']],
      ['Records', ['Decision Log', 'Activity']],
      ['Connections', ['Other assistants']],
      ['Settings', ['Settings']],
    ]);
    await mount(<MoreScreen />, {});
    for (const g of MORE_GROUPS)
      expect(screen.getByRole('header', { name: g.title.toUpperCase() })).toBeTruthy();
    for (const tab of MORE_TABS) {
      expect(screen.getByLabelText(`Open ${tab.title}`)).toBeTruthy();
    }
    await press('Open People');
    expect(mockPush).toHaveBeenCalledWith('/people');
  });

  it('shows what waits on each screen, and leaves out what can\u2019t load', async () => {
    await mount(<MoreScreen />, {
      drafts: jest.fn(async () => ({ items: [{ id: 'd1' }, { id: 'd2' }], next_cursor: 'more' })),
      engineeringItems: jest.fn(async () => Promise.reject(new Error('offline'))),
      securityReport: jest.fn(async () => ({ open_findings: 1 })),
    });
    expect(await screen.findByLabelText('Open Drafts, 2+ drafts')).toBeTruthy();
    expect(screen.getByLabelText('Open Settings, 1 finding to review')).toBeTruthy();
    expect(screen.getByLabelText('Open Engineering')).toBeTruthy();
  });
});
