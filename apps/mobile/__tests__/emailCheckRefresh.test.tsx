/**
 * After an email check, only the screens that show what a check writes
 * reload (#371): an open email, the Google status, and the activity log.
 * Other screens (Tasks, Commitments, Approvals, the thread) don't.
 */
import { act, render, screen, waitFor } from '@testing-library/react-native';
import { Text } from 'react-native';
import type { ReactElement } from 'react';

import type { ApiClient, EmailCheck, EmailView, GoogleStatus, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { PagedList } from '@/components/PagedList';
import { checkOnce } from '@/google/emailCheck';
import { GoogleSettings } from '@/google/GoogleSettings';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import type { Paged } from '@/usePaged';

import EmailScreen from '../app/email/[id]';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), canGoBack: () => true }),
  useLocalSearchParams: () => ({ id: 'e1' }),
  Stack: { Screen: () => null },
}));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

/** Finish one email check, which tells subscribed screens to reload. */
async function finishCheck() {
  const busy: EmailCheck = { result: 'checking', checking: true };
  const idle: EmailCheck = { result: 'idle', checking: false };
  const api = { checkEmail: async () => busy, emailCheckStatus: async () => idle };
  const call = (<T,>(fn: (a: ApiClient) => Promise<T>) => fn(api as unknown as ApiClient)) as <T>(
    fn: (a: ApiClient) => Promise<T>,
  ) => Promise<T>;
  await act(async () => {
    expect(await checkOnce(call, () => undefined, async () => undefined)).toBe(true);
  });
}

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(), ...api };
  const passkeys = { create: jest.fn(), get: jest.fn() };
  await render(
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      {ui}
    </AuthProvider>,
  );
}

function fakeList(refresh: jest.Mock): Paged<string> {
  return {
    items: [],
    loading: false,
    refreshing: false,
    error: null,
    refresh,
    loadMore: jest.fn(async () => undefined),
  } as unknown as Paged<string>;
}

function Lists({ affected, other }: { affected: jest.Mock; other: jest.Mock }) {
  return (
    <>
      <PagedList list={fakeList(affected)} keyOf={(s) => s} render={(s) => <Text>{s}</Text>} emptyTitle="A" afterEmailCheck />
      <PagedList list={fakeList(other)} keyOf={(s) => s} render={(s) => <Text>{s}</Text>} emptyTitle="B" />
    </>
  );
}

function Polled({ load }: { load: () => void }) {
  useRefreshOnFocus(load, { everyMs: 60_000 });
  return null;
}

describe('reload after an email check', () => {
  it('reloads only lists that opt in', async () => {
    const affected = jest.fn();
    const other = jest.fn();
    const thread = jest.fn();
    await render(
      <>
        <Lists affected={affected} other={other} />
        <Polled load={thread} />
      </>,
    );
    await finishCheck();
    expect(affected).toHaveBeenCalledTimes(1);
    expect(other).not.toHaveBeenCalled();
    expect(thread).not.toHaveBeenCalled();
  });

  it('reloads the Google status counts', async () => {
    const before: GoogleStatus = {
      configured: true,
      connected: true,
      status: 'active',
      account: 'owner@example.com',
      last_sync_at: null,
      last_sync_outcome: null,
      emails: 12,
      open_items: 3,
      receipts: [],
    };
    const googleStatus = jest
      .fn()
      .mockResolvedValueOnce(before)
      .mockResolvedValue({ ...before, emails: 15, open_items: 5 });
    await mount(<GoogleSettings open={jest.fn()} />, { googleStatus });
    await waitFor(() => expect(screen.getByText(/12 emails/)).toBeTruthy());
    await finishCheck();
    await waitFor(() => expect(screen.getByText(/15 emails/)).toBeTruthy());
    expect(googleStatus).toHaveBeenCalledTimes(2);
  });

  it('reloads an open email the check has just read', async () => {
    const pending: EmailView = {
      id: 'e1',
      received_at: '2026-12-04T09:00:00Z',
      sender: 'Power Co <billing@power.example>',
      subject: 'Your bill',
      body: 'Your bill is $84.20.',
      flags: [],
      read_status: 'pending',
      items: [],
    };
    const read: EmailView = {
      ...pending,
      read_status: 'read',
      items: [
        { id: 'i1', kind: 'bill', on_date: '2026-12-15', at_time: null, amount: '84.20', currency: 'USD', status: 'open' },
      ],
    };
    const email = jest.fn().mockResolvedValueOnce(pending).mockResolvedValue(read);
    await mount(<EmailScreen />, { email, googleStatus: jest.fn(async () => ({ drafts_enabled: false })) });
    await waitFor(() => expect(screen.getByText('Your bill')).toBeTruthy());
    expect(screen.queryByText('Bill USD 84.20, due 2026-12-15')).toBeNull();
    await finishCheck();
    await waitFor(() => expect(screen.getByText('Bill USD 84.20, due 2026-12-15')).toBeTruthy());
  });
});
