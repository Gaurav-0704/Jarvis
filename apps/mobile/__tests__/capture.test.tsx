import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import {
  ApiError,
  type ApiClient,
  type Capture,
  type Me,
  type Message,
  type TaskSuggestions,
  type TaskTurn,
} from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { CAPTURED, CaptureBox, FILING_GIVE_UP_MS, FILING_POLL_MS } from '@/capture/CaptureBox';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const CAP: Capture = {
  id: 'c1',
  body: 'told Sam about the drill',
  task_id: 't1',
  message_id: 'm1',
  created_at: '2026-11-25T10:00:00Z',
};

async function mount(api: Partial<ApiClient>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined), ...api } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      <CaptureBox />
    </AuthProvider>,
  );
  await screen.findByLabelText('Quick capture');
}

async function type(text: string) {
  await act(async () => {
    fireEvent.changeText(screen.getByLabelText('Quick capture'), text);
  });
}

async function press() {
  await act(async () => {
    fireEvent.press(screen.getByRole('button', { name: 'Capture' }));
  });
}

describe('CaptureBox', () => {
  beforeEach(() => mockPush.mockClear());

  it('is disabled until there is text', async () => {
    const capture = jest.fn();
    await mount({ capture });
    expect(screen.getByRole('button', { name: 'Capture' })).toBeDisabled();
    await type('   ');
    expect(screen.getByRole('button', { name: 'Capture' })).toBeDisabled();
    await type('x');
    expect(screen.getByRole('button', { name: 'Capture' })).not.toBeDisabled();
    expect(capture).not.toHaveBeenCalled();
  });

  it('sends the trimmed text, clears the box and links to the task', async () => {
    const capture = jest.fn(async () => CAP);
    await mount({ capture, taskTurn: jest.fn(async () => WORKING) });
    await type('  told Sam about the drill ');
    await press();
    await waitFor(() => expect(screen.getByText(CAPTURED)).toBeTruthy());
    expect(capture).toHaveBeenCalledWith('told Sam about the drill');
    expect(screen.getByLabelText('Quick capture').props.value).toBe('');
    fireEvent.press(screen.getByRole('link', { name: 'Open the task' }));
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/task/[id]', params: { id: 't1' } });
  });

  // The click-through (#78): after a capture, say when it's filed and link
  // straight to the suggestions waiting in its task.
  const reply: Message = { id: 'm2', task_id: 't1', role: 'assistant', body: 'Suggestions…', created_at: '' };
  const owner: Message = { ...reply, id: 'm1', role: 'user', body: CAP.body };
  const WORKING: TaskTurn = { state: 'working', note: null };
  const DONE: TaskTurn = { state: 'done', note: null };
  const waitingOne = {
    commitments: [{ id: 'c1', status: 'suggested' }],
    facts: [{ id: 'f1', status: 'dismissed' }],
  } as unknown as TaskSuggestions;

  it('says "Filed" and links to the suggestions once the task has its answer', async () => {
    jest.useFakeTimers();
    try {
      const taskTurn = jest
        .fn()
        .mockResolvedValueOnce(WORKING) // still working
        .mockResolvedValue(DONE);
      const taskSuggestions = jest.fn(async () => waitingOne);
      await mount({ capture: jest.fn(async () => CAP), taskTurn, taskSuggestions });
      await type('Mom birthday is may 7');
      await press();
      expect(screen.getByText(CAPTURED)).toBeTruthy();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText(CAPTURED)).toBeTruthy();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText('Filed.')).toBeTruthy();
      await act(async () => {
        fireEvent.press(screen.getByRole('link', { name: 'Review suggestions (1)' }));
      });
      expect(mockPush).toHaveBeenCalledWith({
        pathname: '/task/[id]',
        params: { id: 't1', focus: 'suggestions' },
      });
    } finally {
      jest.useRealTimers();
    }
  });

  it('says when there was nothing to accept, and when filing is slow', async () => {
    jest.useFakeTimers();
    try {
      const taskTurn = jest.fn(async () => DONE);
      await mount({
        capture: jest.fn(async () => CAP),
        taskTurn,
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('just a thought');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText('Filed. Nothing to accept this time.')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'See the reply' })).toBeTruthy();

      taskTurn.mockResolvedValue(WORKING);
      await type('another');
      await press();
      // One check at a time: step tick by tick past the give-up time.
      for (let ms = 0; ms <= FILING_GIVE_UP_MS + FILING_POLL_MS; ms += FILING_POLL_MS) {
        await act(async () => {
          jest.advanceTimersByTime(FILING_POLL_MS);
        });
      }
      expect(screen.getByText('Still filing.')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'Open the task to follow it' })).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });

  // #361: an assistant line ("Asking Life Admin.") is not the end of the
  // turn; only the turn's own state is. A refusal says why.
  it('waits for the turn to end, not for the first reply, and shows a refusal', async () => {
    jest.useFakeTimers();
    try {
      const asking: Message = { ...reply, body: 'Asking Life Admin.' };
      const refusal = 'Nothing usable came back for this one.';
      const taskTurn = jest
        .fn()
        .mockResolvedValueOnce(WORKING)
        .mockResolvedValue({ state: 'stopped', note: refusal });
      await mount({
        capture: jest.fn(async () => CAP),
        taskMessages: jest.fn(async () => ({ items: [asking, owner], next_cursor: null })),
        taskTurn,
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('Mom birthday is may 7');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText(CAPTURED)).toBeTruthy();
      expect(screen.queryByText('Filed. Nothing to accept this time.')).toBeNull();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText(refusal)).toBeTruthy();
      expect(screen.queryByText('Filed. Nothing to accept this time.')).toBeNull();
      expect(screen.getByRole('link', { name: 'See the reply' })).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });

  // #392: one check at a time; a slow answer is not stacked with more.
  it('does not overlap checks while one is still pending', async () => {
    jest.useFakeTimers();
    try {
      let answer: (t: TaskTurn) => void = () => undefined;
      const taskTurn = jest.fn(() => new Promise<TaskTurn>((resolve) => (answer = resolve)));
      await mount({
        capture: jest.fn(async () => CAP),
        taskTurn,
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('x');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS * 4);
      });
      expect(taskTurn).toHaveBeenCalledTimes(1);
      await act(async () => {
        answer(WORKING);
      });
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(taskTurn).toHaveBeenCalledTimes(2);
    } finally {
      jest.useRealTimers();
    }
  });

  // #392 review: a request that never answers still ends in "Still filing."
  it('gives up on time even when a check never answers', async () => {
    jest.useFakeTimers();
    try {
      const taskTurn = jest.fn(() => new Promise<TaskTurn>(() => undefined));
      await mount({ capture: jest.fn(async () => CAP), taskTurn });
      await type('x');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_GIVE_UP_MS + 1);
      });
      expect(taskTurn).toHaveBeenCalledTimes(1);
      expect(screen.getByText('Still filing.')).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });

  it('says filing stopped when the turn stopped with no note', async () => {
    jest.useFakeTimers();
    try {
      await mount({
        capture: jest.fn(async () => CAP),
        taskTurn: jest.fn(async () => ({ state: 'stopped', note: null }) as TaskTurn),
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('x');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText(/Filing stopped/)).toBeTruthy();
      expect(screen.queryByText('Filed. Nothing to accept this time.')).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });

  it('says so when filing failed', async () => {
    jest.useFakeTimers();
    try {
      await mount({
        capture: jest.fn(async () => CAP),
        taskTurn: jest.fn(async () => ({ state: 'failed', note: null }) as TaskTurn),
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('x');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText(/Filing didn.t finish/)).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });

  it('keeps the text and says so when the capture fails', async () => {
    const capture = jest.fn(async () => {
      throw new ApiError(500, 'boom');
    });
    await mount({ capture });
    await type('remember the dentist');
    await press();
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn.t capture that \(500\)/);
    expect(screen.getByLabelText('Quick capture').props.value).toBe('remember the dentist');
    expect(screen.queryByText(CAPTURED)).toBeNull();
    expect(screen.queryByRole('link')).toBeNull();
  });
});
