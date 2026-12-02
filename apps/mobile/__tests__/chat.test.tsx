import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { ApiError } from '@/api/client';
import type { ApiClient, Me, Message } from '@/api/client';
import { qs } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { Thread } from '@/chat/Thread';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const msg = (id: string, role: Message['role'], body: string): Message => ({
  id,
  task_id: null,
  role,
  body,
  created_at: '2026-11-22T00:00:00Z',
});

function mount(api: Partial<ApiClient>, props: Partial<Parameters<typeof Thread>[0]> = {}) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined), ...api } as unknown as ApiClient;
  return render(
    <AuthProvider store={store} makeClient={() => client}>
      <Thread
        threadKey="main"
        load={(a, c) => a.chatMessages(c)}
        send={(a, b) => a.sendChat(b)}
        emptyTitle="Chat with Friday"
        {...props}
      />
    </AuthProvider>,
  );
}

describe('Thread', () => {
  it('shows the empty state for a new thread', async () => {
    await mount({ chatMessages: jest.fn(async () => ({ items: [], next_cursor: null })) });
    await waitFor(() => expect(screen.getByText('Chat with Friday')).toBeTruthy());
  });

  it('renders messages and sends a new one', async () => {
    const sendChat = jest.fn(async () => ({
      messages: [msg('m3', 'user', 'Book the dentist'), msg('m4', 'system', 'not connected')],
    }));
    await mount({
      chatMessages: jest.fn(async () => ({ items: [msg('m1', 'user', 'Hello')], next_cursor: null })),
      sendChat,
    });
    await waitFor(() => expect(screen.getByText('Hello')).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Message'), '  Book the dentist ');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send' }));
    });
    expect(sendChat).toHaveBeenCalledWith('Book the dentist');
    expect(screen.getByText('not connected')).toBeTruthy();
    expect(screen.getByLabelText('Message').props.value).toBe('');
  });

  it('keeps the draft and shows an error when sending fails', async () => {
    await mount({
      chatMessages: jest.fn(async () => ({ items: [msg('m1', 'user', 'Hello')], next_cursor: null })),
      sendChat: jest.fn(async () => Promise.reject(new ApiError(500, 'boom'))),
    });
    await waitFor(() => expect(screen.getByText('Hello')).toBeTruthy());
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Message'), 'retry me');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send' }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn't send/);
    expect(screen.getByLabelText('Message').props.value).toBe('retry me');
  });

  it('shows a load error', async () => {
    await mount({ chatMessages: jest.fn(async () => Promise.reject(new ApiError(500, 'x'))) });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Couldn't load/));
  });
});

describe('qs', () => {
  it('skips empty values and encodes the rest', () => {
    expect(qs({ a: null, b: undefined, c: '' })).toBe('');
    expect(qs({ cursor: 'a/b=', status: 'open' })).toBe('?cursor=a%2Fb%3D&status=open');
  });
});
