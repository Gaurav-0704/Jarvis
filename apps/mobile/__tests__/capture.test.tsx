import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import {
  ApiError,
  type ApiClient,
  type Capture,
  type Me,
  type Message,
  type TaskSuggestions,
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
    await mount({ capture, taskMessages: jest.fn(async () => ({ items: [], next_cursor: null })) });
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
  const waitingOne = {
    commitments: [{ id: 'c1', status: 'suggested' }],
    facts: [{ id: 'f1', status: 'dismissed' }],
  } as unknown as TaskSuggestions;

  it('says "Filed" and links to the suggestions once the task has its answer', async () => {
    jest.useFakeTimers();
    try {
      const taskMessages = jest
        .fn()
        .mockResolvedValueOnce({ items: [owner], next_cursor: null }) // still working
        .mockResolvedValue({ items: [reply, owner], next_cursor: null });
      const taskSuggestions = jest.fn(async () => waitingOne);
      await mount({ capture: jest.fn(async () => CAP), taskMessages, taskSuggestions });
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
      const taskMessages = jest.fn(async () => ({ items: [reply, owner], next_cursor: null }));
      await mount({
        capture: jest.fn(async () => CAP),
        taskMessages,
        taskSuggestions: jest.fn(async () => ({ commitments: [], facts: [] })),
      });
      await type('just a thought');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_POLL_MS);
      });
      expect(screen.getByText('Filed. Nothing to accept this time.')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'See the reply' })).toBeTruthy();

      taskMessages.mockResolvedValue({ items: [owner], next_cursor: null });
      await type('another');
      await press();
      await act(async () => {
        jest.advanceTimersByTime(FILING_GIVE_UP_MS + FILING_POLL_MS);
      });
      expect(screen.getByText('Still filing.')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'Open the task to follow it' })).toBeTruthy();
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
