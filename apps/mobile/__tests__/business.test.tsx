import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import type { ApiClient, Draft, Me, Posted } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { Thread } from '@/chat/Thread';
import { BUSINESS_QUICK } from '@/tasks/business';

import DraftsScreen, { DISCARD_CONFIRM, DRAFTS_NOTE } from '../app/(tabs)/drafts';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
  useLocalSearchParams: () => ({ id: 't1' }),
  Stack: { Screen: () => null },
}));

const mockSetString = jest.fn(async (_text: string) => true);
jest.mock('expo-clipboard', () => ({ setStringAsync: (t: string) => mockSetString(t) }));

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
  const target = await screen.findByLabelText(label);
  await act(async () => {
    fireEvent.press(target);
  });
}

const draft = (over: Partial<Draft> = {}): Draft => ({
  id: 'd1',
  task_id: 't1',
  message_id: 'm1',
  kind: 'post',
  title: 'Faster onboarding',
  audience: 'founders',
  channel: 'LinkedIn',
  body: 'We cut onboarding to 3 days.',
  status: 'draft',
  edited: false,
  created_at: '2026-12-05T10:00:00Z',
  updated_at: '2026-12-05T10:00:00Z',
  ...over,
});

describe('Drafts (#138)', () => {
  it('copies a draft on a phone too (expo-clipboard, #261)', async () => {
    mockSetString.mockResolvedValueOnce(true);
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
    });
    await press('Copy');
    expect(mockSetString).toHaveBeenCalledWith('We cut onboarding to 3 days.');
    expect(screen.getByText('Copied.')).toBeTruthy();
  });

  it('says to select the text when copying fails', async () => {
    mockSetString.mockRejectedValueOnce(new Error('no clipboard'));
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
    });
    await press('Copy');
    expect(screen.getByText('Select the text to copy it.')).toBeTruthy();
  });

  it('lists drafts with no way to send, post or schedule them', async () => {
    const drafts = jest.fn(async () => ({ items: [draft()], next_cursor: null }));
    await mount(<DraftsScreen />, { drafts });
    expect(await screen.findByText('Faster onboarding')).toBeTruthy();
    expect(screen.getByText(DRAFTS_NOTE)).toBeTruthy();
    expect(screen.getByText('Post · founders · LinkedIn')).toBeTruthy();
    expect(screen.getByLabelText('Edit')).toBeTruthy();
    expect(screen.getByLabelText('Discard')).toBeTruthy();
    for (const word of [/send/i, /post now/i, /publish/i, /schedule/i, /share/i]) {
      expect(screen.queryAllByRole('button', { name: word })).toEqual([]);
    }
  });

  it('edits a draft and marks it edited after checking', async () => {
    const editDraft = jest.fn(async (_id: string, patch: { body?: string }) =>
      draft({ body: patch.body, edited: true }),
    );
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
      editDraft,
    });
    await press('Edit');
    fireEvent.changeText(await screen.findByLabelText('Draft text'), 'New copy.');
    await press('Save');
    expect(editDraft).toHaveBeenCalledWith('d1', { body: 'New copy.' });
    expect(await screen.findByText('New copy.')).toBeTruthy();
    expect(screen.getByText('edited after checking')).toBeTruthy();
  });

  // #368: Discard asks first; "Keep it" leaves the draft alone.
  it('discards a draft only after a confirmation', async () => {
    const discardDraft = jest.fn(async () => draft({ status: 'discarded' }));
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
      discardDraft,
    });
    await press('Discard');
    expect(discardDraft).not.toHaveBeenCalled();
    expect(screen.getByText(DISCARD_CONFIRM)).toBeTruthy();
    await press('Keep it');
    expect(discardDraft).not.toHaveBeenCalled();
    expect(screen.queryByText(DISCARD_CONFIRM)).toBeNull();
    expect(screen.getByText('Faster onboarding')).toBeTruthy();

    await press('Discard');
    await press('Yes, discard');
    expect(discardDraft).toHaveBeenCalledWith('d1');
    expect(screen.queryByText('Faster onboarding')).toBeNull();
  });

  // #368 review: a double tap on "Yes, discard" sends one request.
  it('sends one discard on a double tap', async () => {
    let done: () => void = () => undefined;
    const discardDraft = jest.fn(
      () => new Promise((resolve) => (done = () => resolve(draft({ status: 'discarded' })))),
    );
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
      discardDraft,
    });
    await press('Discard');
    await press('Yes, discard');
    expect(screen.getByLabelText('Yes, discard')).toBeDisabled();
    await press('Yes, discard');
    expect(discardDraft).toHaveBeenCalledTimes(1);
    await act(async () => {
      done();
    });
    expect(screen.queryByText('Faster onboarding')).toBeNull();
  });

  // #368: an edit can be cancelled, and the next edit starts from the saved text.
  it('cancels an edit without saving', async () => {
    const editDraft = jest.fn();
    await mount(<DraftsScreen />, {
      drafts: jest.fn(async () => ({ items: [draft()], next_cursor: null })),
      editDraft,
    });
    const saved = draft().body;
    await press('Edit');
    fireEvent.changeText(await screen.findByLabelText('Draft text'), 'Scrap this.');
    await press('Cancel');
    expect(editDraft).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('Draft text')).toBeNull();
    expect(screen.getByText(saved)).toBeTruthy();
    await press('Edit');
    expect(screen.getByLabelText('Draft text').props.value).toBe(saved);
  });
});

describe('Ask the board (#141)', () => {
  it('sends exactly the text the server recognises', async () => {
    const posted: Posted = { messages: [] } as unknown as Posted;
    const send = jest.fn(async (_body: string) => posted);
    await mount(
      <Thread
        threadKey="task:t1"
        load={async () => ({ items: [], next_cursor: null })}
        send={(_api, body) => send(body)}
        emptyTitle="Empty"
        quick={BUSINESS_QUICK}
      />,
      {},
    );
    await press('Ask the board');
    expect(send).toHaveBeenCalledWith('Ask the board');
  });

  it('shows no board button without quick messages', async () => {
    await mount(
      <Thread
        threadKey="task:t2"
        load={async () => ({ items: [], next_cursor: null })}
        send={jest.fn()}
        emptyTitle="Empty"
      />,
      {},
    );
    expect(screen.queryByLabelText('Ask the board')).toBeNull();
  });
});
