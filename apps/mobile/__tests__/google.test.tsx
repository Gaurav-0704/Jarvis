import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { Platform, Text } from 'react-native';
import { StrictMode } from 'react';
import type { ReactElement } from 'react';

import { ApiError, RequestTimeoutError, StepUpRequiredError, UnauthorizedError } from '@/api/client';
import type { ApiClient, DeletionReceipt, EmailView, GoogleStatus, Me } from '@/api/client';
import { AuthProvider, useAuth } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { accessSentence, accessTag } from '@/google/access';
import { GoogleSettings, isGoogleConsentUrl, receiptSummary } from '@/google/GoogleSettings';
import { routeFor, sourceLabel } from '@/sources';

import EmailScreen, { itemLine } from '../app/email/[id]';
import { showWholeCard } from '../testing/approvalCard';
import GoogleCallbackScreen, { callbackParams, forgetCallbackParams, REDEEM_TIMEOUT_MS } from '../app/google-callback';

const mockReplace = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: mockReplace, canGoBack: () => true }),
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

async function mount(
  ui: ReactElement,
  api: Partial<Record<keyof ApiClient, jest.Mock>>,
  store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} },
) {
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    stepUpOptions: jest.fn(async () => ({ challenge_id: 'c', options: {} })),
    stepUpVerify: jest.fn(async () => undefined),
    googleStatus: jest.fn(async () => CONNECTED),
    ...api,
  };
  const passkeys = { create: jest.fn(async () => ({ id: 'n' })), get: jest.fn(async () => ({ id: 'p' })) };
  const view = await render(
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      {ui}
    </AuthProvider>,
  );
  return { client, passkeys, view, wrap: (child: ReactElement) => (
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      {child}
    </AuthProvider>
  ) };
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

  it.each([
    ['ok', null],
    ['partial', 'Some emails couldn’t be fetched; the next check tries them again.'],
    ['error', 'The last check couldn’t reach Gmail; it will try again.'],
  ])('says how the last sync went (%s, #177)', async (outcome, line) => {
    await mount(<GoogleSettings open={jest.fn()} />, {
      googleStatus: jest.fn(async () => ({
        ...CONNECTED,
        last_sync_at: '2026-12-04T10:00:00Z',
        last_sync_outcome: outcome,
      })),
    });
    await waitFor(() => expect(screen.getByText(/12 emails synced/)).toBeTruthy());
    if (line) expect(screen.getByText(new RegExp(line))).toBeTruthy();
    expect(screen.queryByText(/couldn’t/)).toBe(line ? screen.getByText(/couldn’t/) : null);
  });

  it.each([
    [{}, 'Read-only.'],
    [{ drafts_enabled: true }, 'Reads mail; creates drafts (never sends), each with your approval.'],
    [
      { drafts_enabled: true, calendar_enabled: true },
      'Reads mail; creates drafts (never sends) and adds events to its own calendar, each with your approval.',
    ],
  ])('the card names what was granted (%o, #375)', async (granted, sentence) => {
    await mount(<GoogleSettings open={jest.fn()} />, {
      googleStatus: jest.fn(async () => ({ ...CONNECTED, ...granted })),
    });
    await waitFor(() => expect(screen.getByText(/12 emails synced/)).toBeTruthy());
    expect(screen.getByText(new RegExp(`^${sentence.replace(/[().]/g, '\\$&')}`))).toBeTruthy();
  });

  it('the card with only the calendar granted names just that (#375)', async () => {
    await mount(<GoogleSettings open={jest.fn()} />, {
      googleStatus: jest.fn(async () => ({ ...CONNECTED, calendar_enabled: true })),
    });
    expect(
      await screen.findByText(/^Reads mail; adds events to its own calendar, each with your approval\. 12 emails/),
    ).toBeTruthy();
    expect(screen.queryByText(/drafts \(never sends\)/)).toBeNull();
  });

  it('a connection waiting for a reconnect claims no access, whatever the stored scope (#375)', async () => {
    await mount(<GoogleSettings open={jest.fn()} />, {
      googleStatus: jest.fn(async () => ({
        ...CONNECTED,
        status: 'needs_reconnect' as const,
        drafts_enabled: true,
        calendar_enabled: true,
      })),
    });
    expect(await screen.findByText(/Google no longer accepts this connection/)).toBeTruthy();
    expect(screen.queryByText(/Reads mail|Read-only/)).toBeNull();
    expect(screen.queryByLabelText('Assistant calendar')).toBeNull();
    expect(screen.queryByLabelText('Gmail drafts')).toBeNull();
  });

  it('short tags follow the grant (#375)', () => {
    expect(accessTag({})).toBe('read-only');
    expect(accessTag({ drafts_enabled: true })).toBe('read, drafts');
    expect(accessTag({ calendar_enabled: true })).toBe('read, calendar');
    expect(accessSentence({ calendar_enabled: true })).toBe(
      'Reads mail; adds events to its own calendar, each with your approval.',
    );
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

/** The browser's address bar, for the native test environment: a new page
 * load at this URL. Clearing it empties the search, as a browser does. */
function atUrl(search: string): jest.Mock {
  forgetCallbackParams();
  const location = { search, pathname: '/app/google-callback' };
  const replaceState = jest.fn(() => {
    location.search = '';
  });
  Object.assign(window, { location, history: { replaceState } });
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
    expect(googleCallback).toHaveBeenCalledWith('4/abc', 'st8', expect.anything());
    expect(replaceState).toHaveBeenCalledWith(null, '', '/app/google-callback');
  });

  it('Back to Settings returns to Settings › Connections, where Gmail is (#648 review)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = jest.fn(async () => ({
      connected: true,
      account: 'owner@example.com',
      reconnected: false,
    }));
    await mount(<GoogleCallbackScreen />, { googleCallback });
    await waitFor(() => expect(screen.getByText('Connected owner@example.com (read-only).')).toBeTruthy());
    mockReplace.mockClear();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Back to Settings' }));
    });
    expect(mockReplace).toHaveBeenCalledWith(expect.stringMatching(/(^|\/app)\/settings\/connections$/));
  });

  const connected = () =>
    jest.fn(async () => ({ connected: true, account: 'owner@example.com', reconnected: false }));

  it('names what Google granted, not "read-only", when drafts and calendar were granted (#375)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    await mount(<GoogleCallbackScreen />, {
      googleCallback: connected(),
      googleStatus: jest.fn(async () => ({ ...CONNECTED, drafts_enabled: true, calendar_enabled: true })),
    });
    expect(await screen.findByText('Connected owner@example.com (read, drafts, calendar).')).toBeTruthy();
    expect(screen.queryByText(/read-only/)).toBeNull();
  });

  it('claims no scope when the connection isn’t active (#375)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    await mount(<GoogleCallbackScreen />, {
      googleCallback: connected(),
      googleStatus: jest.fn(async () => ({
        ...CONNECTED,
        status: 'needs_reconnect' as const,
        calendar_enabled: true,
      })),
    });
    expect(await screen.findByText('Connected owner@example.com.')).toBeTruthy();
  });

  it('claims no scope when the granted scopes can’t be read (#375)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    await mount(<GoogleCallbackScreen />, {
      googleCallback: connected(),
      googleStatus: jest.fn(async () => {
        throw new ApiError(500, 'internal');
      }),
    });
    expect(await screen.findByText('Connected owner@example.com.')).toBeTruthy();
  });
  const tick = () => act(async () => new Promise<void>((resolve) => setTimeout(resolve, 0)));

  it('a remount on the same page load redeems the code once and shows the result (#367)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = connected();
    const { view, wrap } = await mount(<GoogleCallbackScreen key="first" />, { googleCallback });
    // A real unmount and mount (the sign-in gate re-rendering the route).
    await view.rerender(wrap(<GoogleCallbackScreen key="second" />));
    await waitFor(() => expect(screen.getByText('Connected owner@example.com (read-only).')).toBeTruthy());
    expect(googleCallback).toHaveBeenCalledTimes(1);
    expect(googleCallback).toHaveBeenCalledWith('4/abc', 'st8', expect.anything());
    expect(screen.queryByText(/link is incomplete/)).toBeNull();
  });

  it('under React StrictMode the code is redeemed once', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = connected();
    await mount(
      <StrictMode>
        <GoogleCallbackScreen />
      </StrictMode>,
      { googleCallback },
    );
    await waitFor(() => expect(screen.getByText('Connected owner@example.com (read-only).')).toBeTruthy());
    expect(googleCallback).toHaveBeenCalledTimes(1);
  });

  it('a link without a code says so and sends nothing', async () => {
    atUrl('?state=st8');
    const googleCallback = connected();
    await mount(<GoogleCallbackScreen />, { googleCallback });
    expect(await screen.findByText('The link is incomplete. Start again from Settings.')).toBeTruthy();
    expect(googleCallback).not.toHaveBeenCalled();
  });

  it('after the page is left, coming back in-app never resends the old code', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = connected();
    const { view, wrap } = await mount(<GoogleCallbackScreen />, { googleCallback });
    await waitFor(() => expect(googleCallback).toHaveBeenCalledTimes(1));
    window.location.pathname = '/app/settings';
    await view.rerender(wrap(<Text>Settings</Text>)); // left
    await tick();
    window.location.pathname = '/app/google-callback';
    await view.rerender(wrap(<GoogleCallbackScreen />)); // back, address bar already cleared
    expect(await screen.findByText(/link is incomplete/)).toBeTruthy();
    expect(googleCallback).toHaveBeenCalledTimes(1);
  });

  it('a gate swap longer than a tick, mid-redemption, still shows the result', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    type Done = { connected: boolean; account: string; reconnected: boolean };
    let finish: (v: Done) => void = () => undefined;
    const googleCallback = jest.fn(() => new Promise<Done>((resolve) => (finish = resolve)));
    const { view, wrap } = await mount(<GoogleCallbackScreen />, { googleCallback });
    await waitFor(() => expect(googleCallback).toHaveBeenCalledTimes(1));
    await view.rerender(wrap(<Text>Loading</Text>)); // the gate swaps the screen out, same address
    await tick();
    await tick();
    await act(async () => finish({ connected: true, account: 'owner@example.com', reconnected: false }));
    await tick();
    await view.rerender(wrap(<GoogleCallbackScreen />)); // the gate brings it back
    expect(await screen.findByText('Connected owner@example.com (read-only).')).toBeTruthy();
    expect(googleCallback).toHaveBeenCalledTimes(1);
  });

  it('a redemption that hangs ends in an error after the deadline', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    jest.useFakeTimers();
    try {
      const googleCallback = jest.fn(
        (_code: string, _state: string, signal?: AbortSignal) =>
          new Promise((_resolve, reject) => {
            signal?.addEventListener('abort', () => reject(new RequestTimeoutError()));
          }),
      );
      await mount(<GoogleCallbackScreen />, { googleCallback });
      expect(screen.getByText('Connecting Gmail…')).toBeTruthy();
      await act(async () => {
        jest.advanceTimersByTime(REDEEM_TIMEOUT_MS);
      });
      expect(await screen.findByText(/Connecting took too long/)).toBeTruthy();
      expect(googleCallback).toHaveBeenCalledTimes(1);
    } finally {
      jest.useRealTimers();
    }
  });

  it('a redeem refused as signed out leaves nothing for the next sign-in', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    const googleCallback = jest.fn(async () => {
      throw new UnauthorizedError(401, 'unauthorized');
    });
    const { view, wrap } = await mount(<GoogleCallbackScreen />, { googleCallback });
    await waitFor(() => expect(googleCallback).toHaveBeenCalledTimes(1));
    await tick();
    // Same tab, same address: the gate swaps the screen back after a sign-in.
    await view.rerender(wrap(<GoogleCallbackScreen key="next-sign-in" />));
    expect(await screen.findByText('The link is incomplete. Start again from Settings.')).toBeTruthy();
    expect(screen.queryByText(/(401)/)).toBeNull();
    expect(googleCallback).toHaveBeenCalledTimes(1);
  });

  it('after sign-out, the next owner never sees the last result', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    let signOut: () => Promise<void> = async () => undefined;
    function Probe() {
      signOut = useAuth().signOut;
      return null;
    }
    const googleCallback = connected();
    const { view, wrap } = await mount(
      <>
        <Probe />
        <GoogleCallbackScreen />
      </>,
      { googleCallback, logout: jest.fn(async () => undefined) },
    );
    expect(await screen.findByText('Connected owner@example.com (read-only).')).toBeTruthy();
    await act(async () => signOut());
    await view.rerender(
      wrap(
        <>
          <Probe />
          <GoogleCallbackScreen key="owner-b" />
        </>,
      ),
    );
    expect(await screen.findByText('The link is incomplete. Start again from Settings.')).toBeTruthy();
    expect(screen.queryByText(/owner@example.com/)).toBeNull();
    expect(googleCallback).toHaveBeenCalledTimes(1);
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

  it('says when refusing the grant also ended the existing connection (#179)', async () => {
    atUrl('?code=4%2Fabc&state=st8');
    await mount(<GoogleCallbackScreen />, {
      googleCallback: jest.fn(async () => {
        throw new ApiError(400, 'scope_refused_reconnect');
      }),
    });
    await waitFor(() => expect(screen.getByText(/more than read-only access/)).toBeTruthy());
    expect(screen.getByText(/ended the existing Gmail connection/)).toBeTruthy();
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

  it.each([
    ['Mark done', 'done', 'done', 'Done. Off your checklist.'],
    ['Dismiss', 'dismiss', 'dismissed', 'Dismissed. Off your checklist.'],
  ])('"%s" closes an open item and hides its actions (#160)', async (label, how, status, meta) => {
    const closeEmailItem = jest.fn(async () => ({ ...EMAIL.items[0]!, status }));
    await mount(<EmailScreen />, { email: jest.fn(async () => EMAIL), closeEmailItem });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: label }));
    });
    expect(closeEmailItem).toHaveBeenCalledWith('i1', how);
    expect(screen.getByText(meta)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Mark done' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Dismiss' })).toBeNull();
  });

  it('a closed item shows its status and no actions (#160)', async () => {
    const done = { ...EMAIL, items: [{ ...EMAIL.items[0]!, status: 'done' }] };
    await mount(<EmailScreen />, { email: jest.fn(async () => done) });
    expect(await screen.findByText('Done. Off your checklist.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Mark done' })).toBeNull();
  });

  it('an item already closed elsewhere (409) reloads the email instead of getting stuck (#160)', async () => {
    const closeEmailItem = jest.fn(async () => {
      throw new ApiError(409, 'not_allowed_when_dismissed');
    });
    const email = jest
      .fn()
      .mockResolvedValueOnce(EMAIL)
      .mockResolvedValue({ ...EMAIL, items: [{ ...EMAIL.items[0]!, status: 'dismissed' }] });
    await mount(<EmailScreen />, { email, closeEmailItem });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: 'Mark done' }));
    });
    expect(email).toHaveBeenCalledTimes(2);
    expect(screen.getByText('This item was already closed. Showing it as it is now.')).toBeTruthy();
    expect(screen.getByText('Dismissed. Off your checklist.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Mark done' })).toBeNull();
    expect(screen.queryByText(/Pull to retry/)).toBeNull();
  });

  it('keeps the item open when the close fails (#160)', async () => {
    const closeEmailItem = jest.fn(async () => {
      throw new ApiError(500, 'internal');
    });
    await mount(<EmailScreen />, { email: jest.fn(async () => EMAIL), closeEmailItem });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: 'Mark done' }));
    });
    expect(screen.getByText("Couldn't update this item (500). Try again.")).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Open Approvals' })).toBeNull();
    expect(screen.getByText('Found by the inbox reader')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Mark done' })).toBeTruthy();
  });

  const MEETING: EmailView = {
    ...EMAIL,
    items: [{ ...EMAIL.items[0]!, kind: 'meeting', at_time: '15:00', amount: null, currency: null }],
  };
  const withCalendar = jest.fn(async () => ({ ...CONNECTED, calendar_enabled: true }));

  it('closing an item clears the notice of the proposal it just expired (#582)', async () => {
    const proposeEvent = jest.fn(async () => ({ approval_id: 'a1' }));
    const closeEmailItem = jest.fn(async () => ({ ...MEETING.items[0]!, status: 'done' }));
    await mount(<EmailScreen />, {
      email: jest.fn(async () => MEETING),
      googleStatus: withCalendar,
      proposeEvent,
      closeEmailItem,
    });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: "Add to my assistant's calendar" }));
    });
    expect(screen.getByText(/Waiting for your approval/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Mark done' }));
    });
    expect(screen.getByText('Done. Off your checklist.')).toBeTruthy();
    expect(screen.queryByText(/Waiting for your approval/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open Approvals' })).toBeNull();
  });

  it('a proposal refused because the item was closed elsewhere reloads the email (#582)', async () => {
    const proposeEvent = jest.fn(async () => {
      throw new ApiError(409, 'not_allowed_when_done');
    });
    const email = jest
      .fn()
      .mockResolvedValueOnce(MEETING)
      .mockResolvedValue({ ...MEETING, items: [{ ...MEETING.items[0]!, status: 'done' }] });
    await mount(<EmailScreen />, { email, googleStatus: withCalendar, proposeEvent });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: "Add to my assistant's calendar" }));
    });
    expect(email).toHaveBeenCalledTimes(2);
    expect(screen.getByText('This item is closed, so nothing was proposed. Showing it as it is now.')).toBeTruthy();
    expect(screen.getByText('Done. Off your checklist.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: "Add to my assistant's calendar" })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open Approvals' })).toBeNull();
    expect(screen.queryByText(/Pull to retry/)).toBeNull();
  });

  it('other refusals still say the proposal failed (#582)', async () => {
    const proposeEvent = jest.fn(async () => {
      throw new ApiError(409, 'calendar_not_enabled');
    });
    const email = jest.fn(async () => MEETING);
    await mount(<EmailScreen />, { email, googleStatus: withCalendar, proposeEvent });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: "Add to my assistant's calendar" }));
    });
    expect(email).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Couldn't propose/)).toBeTruthy();
  });

  const withDrafts = jest.fn(async () => ({ ...CONNECTED, drafts_enabled: true, calendar_enabled: true }));
  const proposeDraft = async () => {
    await act(async () => {
      fireEvent.changeText(await screen.findByLabelText('Reply text'), 'Paid, thanks.');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Propose draft' }));
    });
  };

  it('closing an item keeps the notice of a reply draft still waiting (#582)', async () => {
    const replyDraft = jest.fn(async () => ({ approval_id: 'a2' }));
    const closeEmailItem = jest.fn(async () => ({ ...EMAIL.items[0]!, status: 'done' }));
    await mount(<EmailScreen />, { email: jest.fn(async () => EMAIL), googleStatus: withDrafts, replyDraft, closeEmailItem });
    await proposeDraft();
    expect(screen.getByText(/Waiting for your approval/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Mark done' }));
    });
    expect(screen.getByText('Done. Off your checklist.')).toBeTruthy();
    expect(screen.getByText(/Waiting for your approval/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Open Approvals' })).toBeTruthy();
  });

  it('a close refused with 409 clears that item’s notice, even when the reload fails (#582)', async () => {
    const proposeEvent = jest.fn(async () => ({ approval_id: 'a1' }));
    const closeEmailItem = jest.fn(async () => {
      throw new ApiError(409, 'not_allowed_when_dismissed');
    });
    const email = jest
      .fn()
      .mockResolvedValueOnce(MEETING)
      .mockRejectedValue(new ApiError(500, 'internal'));
    await mount(<EmailScreen />, { email, googleStatus: withCalendar, proposeEvent, closeEmailItem });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: "Add to my assistant's calendar" }));
    });
    expect(screen.getByText(/Waiting for your approval/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Mark done' }));
    });
    expect(screen.queryByText(/Waiting for your approval/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open Approvals' })).toBeNull();
    expect(screen.getByText('This item was already closed. Reopen the email to see it as it is now.')).toBeTruthy();
  });

  it('a proposal refused because the item was closed says to reopen when the reload fails (#582)', async () => {
    const proposeEvent = jest.fn(async () => {
      throw new ApiError(409, 'not_allowed_when_done');
    });
    const email = jest.fn().mockResolvedValueOnce(MEETING).mockRejectedValue(new Error('offline'));
    await mount(<EmailScreen />, { email, googleStatus: withCalendar, proposeEvent });
    await act(async () => {
      fireEvent.press(await screen.findByRole('button', { name: "Add to my assistant's calendar" }));
    });
    expect(
      screen.getByText('This item is closed, so nothing was proposed. Reopen the email to see it as it is now.'),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Open Approvals' })).toBeNull();
  });

  it('a 409 on Propose draft says the proposal failed and keeps the text (#582)', async () => {
    const replyDraft = jest.fn(async () => {
      throw new ApiError(409, 'drafts_not_enabled');
    });
    const email = jest.fn(async () => EMAIL);
    await mount(<EmailScreen />, { email, googleStatus: withDrafts, replyDraft });
    await proposeDraft();
    expect(email).toHaveBeenCalledTimes(1); // not an item refusal: no reload
    expect(screen.getByText(/Couldn't propose \(409\)/)).toBeTruthy();
    expect(screen.getByDisplayValue('Paid, thanks.')).toBeTruthy();
    expect(screen.queryByText(/Waiting for your approval/)).toBeNull();
  });

  it('routes email sources to the email screen', () => {
    expect(routeFor('/email/e1')).toEqual({ pathname: '/email/[id]', params: { id: 'e1' } });
    expect(sourceLabel('email_item')).toBe('Email');
  });
});


describe('signed approvals (ADR 0022)', () => {
  const PENDING = {
    id: 'a1',
    task_id: null,
    action: 'email.draft.create',
    target: 'Draft to bills@power.example',
    summary: 'Create a Gmail draft reply (not sent)',
    risk: 'medium' as const,
    status: 'pending' as const,
    created_at: '2026-12-05T10:00:00Z',
    expires_at: null,
    decided_at: null,
    payload: { to: 'bills@power.example', subject: 'Re: Your bill', body: 'I will pay Friday.' },
    exec_status: 'none' as const,
    executable: true,
  };

  it('shows the exact draft and approves with a passkey over it', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const approveOptions = jest.fn(async () => ({
      challenge_id: 'c9',
      options: { challenge: 'h' },
      payload: { body: 'I will pay Friday.', subject: 'Re: Your bill', to: 'bills@power.example' },
    }));
    const approveVerify = jest.fn(async () => ({ ...PENDING, status: 'approved' }));
    const { passkeys } = await mount(<LiveApproval approval={PENDING} />, {
      approveOptions,
      approveVerify,
    });
    expect(screen.getByText('Gmail draft (not sent) to bills@power.example')).toBeTruthy();
    expect(screen.getByText('Subject: Re: Your bill')).toBeTruthy();
    expect(screen.getByText('I will pay Friday.')).toBeTruthy();
    await showWholeCard(screen);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Approve: / }));
    });
    expect(approveOptions).toHaveBeenCalledWith('a1');
    expect(passkeys.get).toHaveBeenCalledWith({ challenge: 'h' });
    expect(approveVerify).toHaveBeenCalledWith('a1', 'c9', { id: 'p' });
    expect(screen.getByText('approved')).toBeTruthy();
  });

  it('refuses to sign when the server payload differs from what was shown', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const approveOptions = jest.fn(async () => ({
      challenge_id: 'c9',
      options: { challenge: 'h' },
      payload: { ...PENDING.payload, to: 'attacker@evil.example' },
    }));
    const approveVerify = jest.fn();
    const { passkeys } = await mount(<LiveApproval approval={PENDING} />, {
      approveOptions,
      approveVerify,
    });
    await showWholeCard(screen);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Approve: / }));
    });
    expect(passkeys.get).not.toHaveBeenCalled();
    expect(approveVerify).not.toHaveBeenCalled();
    expect(screen.getByText(/changed since it was shown/)).toBeTruthy();
  });

  it('rejects without a passkey', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const rejectApproval = jest.fn(async () => ({ ...PENDING, status: 'rejected' }));
    const { passkeys } = await mount(<LiveApproval approval={PENDING} />, { rejectApproval });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Reject: / }));
    });
    expect(rejectApproval).toHaveBeenCalledWith('a1');
    expect(passkeys.get).not.toHaveBeenCalled();
  });

  it('says why the executor refused', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    await mount(
      <LiveApproval
        approval={{ ...PENDING, status: 'approved', exec_status: 'refused', exec_error: 'outbound_stopped' }}
      />,
      {},
    );
    expect(screen.getByText('Not sent: outbound was stopped.')).toBeTruthy();
  });

  it('shows a stop-all refusal live, without a reload (#370)', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const approveOptions = jest.fn(async () => ({
      challenge_id: 'c9',
      options: { challenge: 'h' },
      payload: PENDING.payload,
    }));
    const approved = { ...PENDING, status: 'approved' as const };
    const approveVerify = jest.fn(async () => approved);
    const approval = jest
      .fn()
      .mockResolvedValueOnce({ ...approved, exec_status: 'executing' })
      .mockResolvedValue({ ...approved, exec_status: 'refused', exec_error: 'outbound_stopped' });
    await mount(<LiveApproval approval={PENDING} pollMs={1} />, { approveOptions, approveVerify, approval });
    await showWholeCard(screen);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Approve: / }));
    });
    await waitFor(() => expect(screen.getByText('Not sent: outbound was stopped.')).toBeTruthy());
    expect(approval).toHaveBeenCalledWith('a1');
    const calls = approval.mock.calls.length;
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(approval.mock.calls.length).toBe(calls); // it stops once refused
  });

  it('proposes a refused action again, which needs a new passkey approval (#370)', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const refused = { ...PENDING, status: 'approved' as const, exec_status: 'refused' as const, exec_error: 'outbound_stopped' };
    const proposeAgain = jest.fn(async () => ({ ...PENDING, id: 'a2' }));
    const approveOptions = jest.fn(async () => ({ challenge_id: 'c2', options: { challenge: 'h2' }, payload: PENDING.payload }));
    const approveVerify = jest.fn(async () => ({ ...PENDING, id: 'a2', status: 'approved' }));
    const { passkeys } = await mount(<LiveApproval approval={refused} pollMs={1} />, {
      proposeAgain,
      approveOptions,
      approveVerify,
      approval: jest.fn(async () => ({ ...PENDING, id: 'a2', status: 'approved', exec_status: 'executed' })),
    });
    expect(screen.queryByRole('button', { name: /^Approve: / })).toBeNull();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Propose again' }));
    });
    expect(proposeAgain).toHaveBeenCalledWith('a1');
    expect(passkeys.get).not.toHaveBeenCalled(); // proposing signs nothing
    expect(screen.queryByRole('button', { name: 'Propose again' })).toBeNull();
    expect(screen.getByText('Not sent: outbound was stopped.')).toBeTruthy(); // the refusal stays
    await showWholeCard(screen);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Approve: / }));
    });
    expect(approveOptions).toHaveBeenCalledWith('a2');
    expect(passkeys.get).toHaveBeenCalledWith({ challenge: 'h2' });
    expect(approveVerify).toHaveBeenCalledWith('a2', 'c2', { id: 'p' });
  });

  it('a card loaded already approved does not check', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const approval = jest.fn(async () => ({ ...PENDING, status: 'approved', exec_status: 'executing' }));
    await mount(<LiveApproval approval={{ ...PENDING, status: 'approved' }} pollMs={1} />, { approval });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(approval).not.toHaveBeenCalled(); // loaded approved: no polling
  });

  it('stops checking when the approved card goes away', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    const approval = jest.fn(async () => ({ ...PENDING, status: 'approved', exec_status: 'executing' }));
    await mount(<LiveApproval approval={PENDING} pollMs={1} />, {
      approval,
      approveOptions: jest.fn(async () => ({ challenge_id: 'c9', options: { challenge: 'h' }, payload: PENDING.payload })),
      approveVerify: jest.fn(async () => ({ ...PENDING, status: 'approved' })),
    });
    await showWholeCard(screen);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: /^Approve: / }));
    });
    await waitFor(() => expect(approval).toHaveBeenCalled());
    await act(async () => {
      screen.unmount();
    });
    const calls = approval.mock.calls.length;
    await new Promise((r) => setTimeout(r, 20));
    expect(approval.mock.calls.length).toBe(calls);
  });

  it('does not wait on a standing or record-only approval', () => {
    const { running } = jest.requireActual('../app/(tabs)/approvals');
    const approved = { ...PENDING, status: 'approved' };
    expect(running(approved)).toBe(true); // control
    expect(running({ ...approved, mode: 'standing' })).toBe(false);
    expect(running({ ...approved, executable: false })).toBe(false);
    expect(running({ ...approved, exec_status: 'refused' })).toBe(false);
  });

  it('offers Propose again only for a stop-switch refusal', async () => {
    const { LiveApproval } = jest.requireActual('../app/(tabs)/approvals');
    await mount(
      <LiveApproval
        approval={{ ...PENDING, status: 'approved', exec_status: 'refused', exec_error: 'payload_changed' }}
      />,
      {},
    );
    expect(screen.getByText('Not run: the signed approval did not check out.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Propose again' })).toBeNull();
  });

  it('lists a calendar event with no guests', () => {
    const { payloadLines } = jest.requireActual('@/approvals/ApprovalCard');
    const lines = payloadLines({
      ...PENDING,
      action: 'calendar.event.create',
      payload: { title: 'Meeting (power.example)', start: 's', end: 'e', time_zone: 'UTC' },
    });
    expect(lines).toContain('No guests are invited.');
  });
});

describe('stop all outbound', () => {
  it('turns on without a passkey and off through step-up', async () => {
    const { OutboundSwitch } = jest.requireActual('@/google/OutboundSwitch');
    const setOutbound = jest
      .fn()
      .mockResolvedValueOnce({ stopped: true })
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce({ stopped: false });
    const { passkeys } = await mount(<OutboundSwitch />, {
      outbound: jest.fn(async () => ({ stopped: false })),
      setOutbound,
    });
    await waitFor(() => expect(screen.getByText('Off')).toBeTruthy());
    await act(async () => {
      fireEvent(screen.getByLabelText('Stop all outbound'), 'valueChange', true);
    });
    expect(screen.getByText('On: nothing leaves the system')).toBeTruthy();
    expect(passkeys.get).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent(screen.getByLabelText('Stop all outbound'), 'valueChange', false);
    });
    expect(passkeys.get).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Off')).toBeTruthy();
  });
});

describe('stop all outbound and kept sessions (ADR 0041)', () => {
  it('turning it on drops the kept copy on this device', async () => {
    const { OutboundSwitch } = jest.requireActual('@/google/OutboundSwitch');
    const unkeep = jest.fn(async () => undefined);
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {}, unkeep };
    const me = jest.fn(async () => ({ ...ME, kept: true }));
    await mount(
      <OutboundSwitch />,
      { me, outbound: jest.fn(async () => ({ stopped: false })), setOutbound: jest.fn(async () => ({ stopped: true })) },
      store,
    );
    await waitFor(() => expect(screen.getByText('Off')).toBeTruthy());
    expect(unkeep).not.toHaveBeenCalled(); // control
    me.mockResolvedValue({ ...ME, kept: false });
    await act(async () => {
      fireEvent(screen.getByLabelText('Stop all outbound'), 'valueChange', true);
    });
    expect(unkeep).toHaveBeenCalled();
  });
});

describe('proposals from the email view', () => {
  it('proposes a reply draft in the owner\'s own words', async () => {
    const replyDraft = jest.fn(async () => ({ approval_id: 'a2' }));
    await mount(<EmailScreen />, {
      email: jest.fn(async () => ({
        id: 'e1',
        received_at: '2026-12-04T09:00:00Z',
        sender: 'Power Co <billing@power.example>',
        subject: 'Your bill',
        body: 'Due soon.',
        flags: [],
        read_status: 'read',
        items: [],
      })),
      googleStatus: jest.fn(async () => ({ ...CONNECTED, drafts_enabled: true })),
      replyDraft,
    });
    await waitFor(() => expect(screen.getByLabelText('Reply text')).toBeTruthy());
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Reply text'), 'I will pay Friday.');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Propose draft' }));
    });
    expect(replyDraft).toHaveBeenCalledWith('e1', 'I will pay Friday.');
    expect(screen.getByText(/Nothing is created until you approve/)).toBeTruthy();
  });
});
