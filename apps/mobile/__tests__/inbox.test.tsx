import { act, fireEvent, render, screen } from '@testing-library/react-native';

import type { ApiClient, InboxEmail, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { formatDateTime } from '@/format';

import InboxScreen, { READ_LABEL, subjectText } from '../app/(tabs)/inbox';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

const BILL = {
  id: 'i1',
  kind: 'bill' as const,
  on_date: '2026-12-20',
  at_time: null,
  amount: '84.20',
  currency: 'USD',
  status: 'open',
};

const email = (over: Partial<InboxEmail> = {}): InboxEmail => ({
  id: 'e1',
  received_at: '2026-12-06T15:00:00Z',
  sender_domain: 'power.example',
  subject: 'Your December bill',
  read_status: 'read',
  skip_reason: null,
  items: [BILL],
  ...over,
});

async function mount(emails: InboxEmail[]) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const api = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    emails: jest.fn(async () => ({ items: emails, next_cursor: null })),
  };
  await render(
    <AuthProvider store={store} makeClient={() => api as unknown as ApiClient}>
      <InboxScreen />
    </AuthProvider>,
  );
  await act(async () => {});
  return api;
}

beforeEach(() => mockPush.mockReset());

describe('Inbox (#391)', () => {
  it('shows each email with its domain, subject, time, items and read status', async () => {
    const api = await mount([
      email(),
      email({
        id: 'e2',
        sender_domain: 'shop.example',
        subject: 'Sale',
        read_status: 'skipped',
        skip_reason: 'category',
        items: [],
      }),
      email({ id: 'e3', sender_domain: 'friend.example', subject: 'Lunch?', read_status: 'pending', items: [] }),
      email({
        id: 'e4',
        sender_domain: 'bank.example',
        subject: 'Statement',
        read_status: 'skipped',
        skip_reason: 'lookup_failed',
        items: [],
      }),
    ]);
    expect(api.emails).toHaveBeenCalled();
    expect(screen.getByText('Your December bill')).toBeTruthy();
    expect(
      screen.getByText(`power.example · ${formatDateTime('2026-12-06T15:00:00Z')}`),
    ).toBeTruthy();
    expect(screen.getByText('Bill USD 84.20, due 2026-12-20')).toBeTruthy();
    expect(screen.getByText('Read')).toBeTruthy();
    // Only the category skip says Promotions or Social; a lookup that gave up
    // doesn't look filtered on purpose (#435 review).
    expect(screen.getAllByText('Skipped (Promotions or Social)')).toHaveLength(1);
    expect(screen.getByText('Not sorted — open to check')).toBeTruthy();
    expect(screen.getByText('Waiting to be read')).toBeTruthy();
  });

  it('opens the email screen on tap', async () => {
    await mount([email({ id: 'abc' })]);
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Email from power.example: Your December bill'));
    });
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/email/[id]', params: { id: 'abc' } });
  });

  it('shows email text as plain text, never as markup or a link', async () => {
    const subject = '<a href="https://evil.example">Click</a> <b>now</b>';
    await mount([email({ subject })]);
    expect(screen.getByText(subject)).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('labels an empty subject and an unknown status', () => {
    expect(subjectText('  ')).toBe('(no subject)');
    expect(READ_LABEL.failed!.label).toBe('Couldn’t be read');
  });

  it('marks closed items, so none reads as open (#160)', async () => {
    await mount([
      email({
        items: [
          { ...BILL, status: 'done' },
          { ...BILL, id: 'i2', status: 'dismissed' },
          { ...BILL, id: 'i3' },
        ],
      }),
    ]);
    expect(screen.getByText('Bill USD 84.20, due 2026-12-20 (done)')).toBeTruthy();
    expect(screen.getByText('Bill USD 84.20, due 2026-12-20 (dismissed)')).toBeTruthy();
    expect(screen.getByText('Bill USD 84.20, due 2026-12-20')).toBeTruthy();
  });

  it('says what to do when there are no emails', async () => {
    await mount([]);
    expect(screen.getByText('No emails yet')).toBeTruthy();
  });
});
