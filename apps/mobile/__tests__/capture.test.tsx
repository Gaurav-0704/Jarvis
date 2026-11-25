import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { ApiError, type ApiClient, type Capture, type Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { CAPTURED, CaptureBox } from '@/capture/CaptureBox';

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
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(), ...api } as unknown as ApiClient;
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
    await mount({ capture });
    await type('  told Sam about the drill ');
    await press();
    await waitFor(() => expect(screen.getByText(CAPTURED)).toBeTruthy());
    expect(capture).toHaveBeenCalledWith('told Sam about the drill');
    expect(screen.getByLabelText('Quick capture').props.value).toBe('');
    fireEvent.press(screen.getByRole('link', { name: "Open the capture's task" }));
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/task/[id]', params: { id: 't1' } });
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
