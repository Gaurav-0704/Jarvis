import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { Platform } from 'react-native';
import type { ReactElement } from 'react';

import { ApiError, StepUpRequiredError } from '@/api/client';
import type { ApiClient, DeletionReceipt, EmailView, GoogleStatus, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { GoogleSettings, isGoogleConsentUrl, receiptSummary } from '@/google/GoogleSettings';
import { routeFor, sourceLabel } from '@/sources';

import EmailScreen, { itemLine } from '../app/email/[id]';
import GoogleCallbackScreen, { callbackParams } from '../app/google-callback';

const mockReplace = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: mockReplace }),
  useLocalSearchParams: () => ({ id: 'e1' }),
  Stack: { Screen: () => null },
}));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const CONSENT = 'https://accounts.google.com/o/oauth2/v2/auth?client_id=c&state=s';
const RECEIPT: DeletionReceipt = {
  id: 'r1',
  created_at: '2026-12-04T10:00:00Z',
  counts: { email_messages: 12, email_items: 3, tokens: 1 },
  revocation: 'revoked',
  audit_seq: 42,
  audit_hash: 'ab'.repeat(32),
};
const DISCONNECTED: GoogleStatus = {
  configured: true,
  connected: false,
  status: null,
  account: null,
  last_sync_at: null,
  last_sync_outcome: null,
  emails: 0,
  open_items: 0,
  receipts: [],
};
const CONNECTED: GoogleStatus = {
  ...DISCONNECTED,
  connected: true,
  status: 'active',
  account: 'owner@example.com',
  emails: 12,
  open_items: 3,
};

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    stepUpOptions: jest.fn(async () => ({ challenge_id: 'c', options: {} })),
    stepUpVerify: jest.fn(async () => undefined),
    ...api,
  };
  const passkeys = { create: jest.fn(async () => ({ id: 'n' })), get: jest.fn(async () => ({ id: 'p' })) };
  await render(
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      {ui}
    </AuthProvider>,
  );
  return { client, passkeys };
}

describe('consent URL check', () => {
  it('accepts only Google’s consent page', () => {
    expect(isGoogleConsentUrl(CONSENT)).toBe(true);
    expect(isGoogleConsentUrl('https://accounts.google.com.evil.example/o/oauth2/v2/auth?x')).toBe(false);
    expect(isGoogleConsentUrl('https://evil.example/?https://accounts.google.com/o/oauth2/v2/auth?')).toBe(false);
    expect(isGoogleConsentUrl('javascript:alert(1)')).toBe(false);
    expect(isGoogleConsentUrl(`${CONSENT}"><script>`)).toBe(false);
  });
});

describe('GoogleSettings', () => {
  const os = Platform.OS;
  beforeEach(() => {
    Platform.OS = 'web';
  });
  afterEach(() => {
    Platform.OS = os;
  });

  it('connects after a passkey check and opens only the consent page', async () => {
    const googleConnect = jest
      .fn()
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce({ authorization_url: CONSENT });
    const open = jest.fn();
    const { passkeys } = await mount(<GoogleSettings open={open} />, {
      googleStatus: jest.fn(async () => DISCONNECTED),
      googleConnect,
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Connect Gmail (read-only)' })).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Connect Gmail (read-only)' }));
    });
    expect(passkeys.get).toHaveBeenCalledTimes(1);
    expect(googleConnect).toHaveBeenCalledTimes(2);
    expect(open).toHaveBeenCalledWith(CONSENT);
  });

  it('says so when Google isn’t configured', async () => {
    await mount(<GoogleSettings open={jest.fn()} />, {
      googleStatus: jest.fn(async () => ({ ...DISCONNECTED, configured: false })),
    });
    await waitFor(() => expect(screen.getByText(/OAuth client is missing/)).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Connect Gmail (read-only)' })).toBeDisabled();
  });

  it('disconnects only after confirming, then shows the receipt', async () => {
    const googleDisconnect = jest.fn(async () => RECEIPT);
    const googleStatus = jest
      .fn()
      .mockResolvedValueOnce(CONNECTED)
      .mockResolvedValueOnce({ ...DISCONNECTED, receipts: [RECEIPT] });
    await mount(<GoogleSettings open={jest.fn()} />, { googleStatus, googleDisconnect });
    await waitFor(() => expect(screen.getByText('owner@example.com')).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Disconnect Gmail' }));
    });
    expect(googleDisconnect).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Yes, disconnect and delete' }));
    });
    expect(googleDisconnect).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Deletion receipt')).toBeTruthy();
    expect(screen.getByText(/Deleted 12 emails, 3 items found in emails, 1 stored grant/)).toBeTruthy();
  });

  it('summarises a failed revocation honestly', () => {
    expect(receiptSummary({ ...RECEIPT, revocation: 'failed' })).toMatch(/didn’t confirm/);
  });
});

/** The browser's address bar, for the native test environment. */
function atUrl(search: string): jest.Mock {
  const replaceState = jest.fn();
  Object.assign(window, {
    location: { search, pathname: '/app/google-callback' },
    history: { replaceState },
  });
  return replaceState;
}

describe('Google callback page', () => {
  it('parses the callback URL', () => {
    expect(callbackParams('?code=4/abc&state=xyz')).toEqual({ code: '4/abc', state: 'xyz' });
    expect(callbackParams('?error=access_denied')).toEqual({ error: 'You declined access.' });
    expect(callbackParams('?code=only')).toHaveProperty('error');
  });

  it('posts code and state once, then clears them from the address bar', async () => {
    const replaceState = atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = jest.fn(async () => ({
      connected: true,
      account: 'owner@example.com',
      reconnected: false,
    }));
    await mount(<GoogleCallbackScreen />, { googleCallback });
    await waitFor(() => expect(screen.getByText('Connected owner@example.com (read-only).')).toBeTruthy());
    expect(googleCallback).toHaveBeenCalledTimes(1);
    expect(googleCallback).toHaveBeenCalledWith('4/abc', 'st8');
    expect(replaceState).toHaveBeenCalledWith(null, '', '/app/google-callback');
  });

  it('explains a refused grant', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    await mount(<GoogleCallbackScreen />, {
      googleCallback: jest.fn(async () => {
        throw new ApiError(400, 'scope_refused');
      }),
    });
    await waitFor(() => expect(screen.getByText(/more than read-only access/)).toBeTruthy());
  });
});

describe('email view', () => {
  const EMAIL: EmailView = {
    id: 'e1',
    received_at: '2026-12-04T09:00:00Z',
    sender: 'Power Co <billing@power.example>',
    subject: 'Your bill',
    body: 'Your bill is $84.20. https://power.example/pay',
    flags: ['hidden_text'],
    read_status: 'read',
    items: [
      {
        id: 'i1',
        kind: 'bill',
        on_date: '2026-12-15',
        at_time: null,
        amount: '84.20',
        currency: 'USD',
        status: 'open',
      },
    ],
  };

  it('shows the visible text, flags and items, with no links', async () => {
    await mount(<EmailScreen />, { email: jest.fn(async () => EMAIL) });
    await waitFor(() => expect(screen.getByText('Your bill')).toBeTruthy());
    expect(screen.getByText('Hidden text was removed.')).toBeTruthy();
    expect(screen.getByText('Bill USD 84.20, due 2026-12-15')).toBeTruthy();
    expect(screen.queryAllByRole('link')).toHaveLength(0);
    expect(itemLine({ ...EMAIL.items[0]!, kind: 'meeting', at_time: '15:00', amount: null })).toBe(
      'Meeting on 2026-12-15 at 15:00',
    );
  });

  it('routes email sources to the email screen', () => {
    expect(routeFor('/email/e1')).toEqual({ pathname: '/email/[id]', params: { id: 'e1' } });
    expect(sourceLabel('email_item')).toBe('Email');
  });
});
