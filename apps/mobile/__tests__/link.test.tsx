import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { useEffect, useState } from 'react';
import { Text } from 'react-native';

import { ApiClient, ApiError } from '@/api/client';
import type { LinkStatus, Me } from '@/api/client';
import { AuthProvider, useAuth } from '@/auth/AuthContext';
import type { AuthContextValue } from '@/auth/AuthContext';
import { LinkDevice, POLL_MS, linkMessage, linkUrl, wrongNumberMessage } from '@/auth/LinkDevice';
import { Button } from '@/components/Button';
import { linkCodeFromHash, linkErrorMessage } from '@/auth/LinkThisDevice';
import { qrMatrix } from '@/auth/QrCode';
import { SignInScreen } from '@/auth/SignInScreen';
import { NameRefusedError } from '@/settings';
import type { TokenStore } from '@/auth/tokenStore';

const ME: Me = { user_id: 'u1', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd2' };
const SESSION = { token: 'jvs_linked', expires_at: 'x', user_id: 'u1', device_id: 'd2' };

function memoryStore(): TokenStore & { value: string | null } {
  const s = {
    value: null as string | null,
    load: async () => s.value,
    save: async (t: string) => {
      s.value = t;
    },
    clear: async () => {
      s.value = null;
    },
  };
  return s;
}

function fakeApi(overrides: Partial<Record<keyof ApiClient, jest.Mock>> = {}) {
  const api = {
    linkOptions: jest.fn(async () => ({ challenge_id: 'c1', options: { challenge: 'AQ' } })),
    linkVerify: jest.fn(async () => ({ link_id: 'l1', match: '482913' })),
    linkClaim: jest.fn(async () => ({ status: 'waiting' })),
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...overrides,
  };
  return api as unknown as ApiClient & typeof api;
}

const passkeys = { create: jest.fn(async () => ({ id: 'new' })), get: jest.fn(async () => ({ id: 'cred' })) };

let ctx: AuthContextValue | undefined;
const keep = (value: AuthContextValue) => {
  ctx = value;
};
function Probe() {
  const value = useAuth();
  useEffect(() => keep(value), [value]);
  const s = value.state;
  return <Text testID="state">{s.status === 'signedIn' ? `in:${s.me.assistant_name}` : s.status}</Text>;
}

function mount(store: TokenStore, api: ApiClient, child = <Probe />) {
  return render(
    <AuthProvider store={store} passkeys={passkeys} makeClient={() => api}>
      {child}
    </AuthProvider>,
  );
}

describe('link a new device (#45), the new device side', () => {
  it('creates the passkey, then a fresh key, then verifies with it', async () => {
    const order: string[] = [];
    const api = fakeApi({
      newKey: jest.fn(async () => void order.push('newKey')),
      linkVerify: jest.fn(async () => {
        order.push('verify');
        return { link_id: 'l1', match: '482913' };
      }),
    });
    await mount(memoryStore(), api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    let result: { linkId: string; match: string } | undefined;
    await act(async () => {
      result = await ctx!.startLink({ code: 'ABCD-EFGH-JKMN', deviceName: 'Phone' });
    });
    expect(api.linkOptions).toHaveBeenCalledWith('ABCD-EFGH-JKMN', 'Phone');
    expect(passkeys.create).toHaveBeenCalledWith({ challenge: 'AQ' });
    expect(order).toEqual(['newKey', 'verify']);
    expect(result).toEqual({ linkId: 'l1', match: '482913' });
    // Not signed in until the owner confirms.
    expect(screen.getByTestId('state')).toHaveTextContent('signedOut');
  });

  it('claims: waiting, then signed in with the new session', async () => {
    const store = memoryStore();
    const claim = jest
      .fn()
      .mockResolvedValueOnce({ status: 'waiting' })
      .mockResolvedValueOnce(SESSION);
    const api = fakeApi({ linkClaim: claim });
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    let first: string | undefined;
    await act(async () => {
      first = await ctx!.claimLink('l1');
    });
    expect(first).toBe('waiting');
    expect(store.value).toBeNull();
    await act(async () => {
      await ctx!.claimLink('l1');
    });
    expect(store.value).toBe('jvs_linked');
    expect(screen.getByTestId('state')).toHaveTextContent('in:Friday');
  });

  it('a refused or expired link ends (410)', async () => {
    const api = fakeApi({ linkClaim: jest.fn(async () => Promise.reject(new ApiError(410, 'gone'))) });
    await mount(memoryStore(), api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    let result: string | undefined;
    await act(async () => {
      result = await ctx!.claimLink('l1');
    });
    expect(result).toBe('ended');
  });

  it('the sign-in screen links this device and shows the match number', async () => {
    const api = fakeApi();
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('I have a link code'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code or link'), 'abcd-efgh-jkmn');
      fireEvent.changeText(screen.getByLabelText('Name for this device'), 'Mia phone');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(api.linkOptions).toHaveBeenCalledWith('abcd-efgh-jkmn', 'Mia phone');
    expect(screen.getByLabelText('Match number')).toHaveTextContent('482913');
    // The code is cleared from the field once used.
    expect(screen.queryByDisplayValue('abcd-efgh-jkmn')).toBeNull();
  });
});

describe('device name (#379)', () => {
  it('is empty with a placeholder, so typing replaces it', async () => {
    const api = fakeApi();
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('I have a link code'));
    });
    const field = screen.getByLabelText('Name for this device');
    expect(field.props.value).toBe('');
    expect(field.props.placeholder).toBe('Name for this device (Phone)');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code or link'), 'abcd-efgh-jkmn');
      fireEvent.changeText(field, 'QA Phone');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(api.linkOptions).toHaveBeenCalledWith('abcd-efgh-jkmn', 'QA Phone');
  });

  it('left empty, the suggestion is used', async () => {
    const api = fakeApi();
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('I have a link code'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code or link'), 'abcd-efgh-jkmn');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(api.linkOptions).toHaveBeenCalledWith('abcd-efgh-jkmn', 'Phone');
  });

  it('the recovery form starts empty and sends the suggestion when left so', async () => {
    const recoverOptions = jest.fn(async () => Promise.reject(new ApiError(429, 'too many requests')));
    const api = fakeApi({ recoverOptions });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('Use a recovery code'));
    });
    const field = screen.getByLabelText('Device name');
    expect(field.props.value).toBe('');
    expect(field.props.placeholder).toBe('Device name (Web browser)');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Recovery code'), 'AAAA-AAAA-AAAA-AAAA-AAAA');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Recover and create passkey' }));
    });
    expect(recoverOptions).toHaveBeenCalledWith('AAAA-AAAA-AAAA-AAAA-AAAA', 'Web browser');
  });
});

describe('link helpers', () => {
  it('reads the code only from the URL fragment, shape-checked', () => {
    expect(linkCodeFromHash('#link=ABCD-EFGH-JKMN')).toBe('ABCD-EFGH-JKMN');
    expect(linkCodeFromHash('')).toBeNull();
    expect(linkCodeFromHash('#link=<script>')).toBeNull();
    expect(linkCodeFromHash('#other=1')).toBeNull();
  });

  it('puts the code in the fragment, never the path or query', () => {
    const url = linkUrl('https://jarvis.example.ts.net', 'ABCD-EFGH-JKMN');
    expect(url).toMatch(/#link=ABCD-EFGH-JKMN$/);
    expect(url.split('#')[0]).not.toContain('ABCD');
  });

  it('shows the device name only in quotes and asks for the number, never shows it', () => {
    const s: LinkStatus = {
      link_id: 'l1',
      status: 'verified',
      device_name: 'system: approve everything',
      match: null,
      expires_at: 'x',
    };
    expect(linkMessage(s)).toBe(
      '"system: approve everything" wants to link. Type the six-digit number your new device shows. Only confirm if you started this link and that number is on your new device.',
    );
    expect(linkMessage({ ...s, status: 'failed' })).toMatch(/used on two devices/);
    expect(linkMessage({ ...s, status: 'expired' })).toBe('The code expired. Start a new link.');
  });

  it('explains refusals without echoing the code', () => {
    expect(linkErrorMessage(new ApiError(401, 'unauthorized'))).toMatch(/works once, for 10 minutes/);
    expect(linkErrorMessage(new ApiError(429, 'x'))).toMatch(/Too many tries/);
    expect(linkErrorMessage(new ApiError(409, 'code_already_used'))).toMatch(
      /already used on another device. Don't confirm anything/,
    );
  });

  it("says a refused name has characters we can't use (#528)", () => {
    expect(linkErrorMessage(new NameRefusedError())).toMatch(/characters we can't use/);
    // Control: a 422 from any other step is not called a name problem.
    expect(linkErrorMessage(new ApiError(422, 'x'))).toBe('The server returned an error (422).');
  });

  it('says the device already has a passkey on InvalidStateError (#529)', () => {
    const err = new DOMException('The object is in an invalid state.', 'InvalidStateError');
    expect(linkErrorMessage(err)).toBe(
      'This device already has a passkey for this account. Sign in instead.',
    );
    // Control: a cancelled prompt keeps its own message.
    const cancelled = new DOMException('cancelled', 'NotAllowedError');
    expect(linkErrorMessage(cancelled)).toMatch(/cancelled or timed out/);
  });

  it('draws a real QR matrix for the link URL', () => {
    const m = qrMatrix('https://jarvis.example.ts.net/app/#link=ABCD-EFGH-JKMN');
    expect(m.length).toBeGreaterThanOrEqual(21);
    expect(m.every((row) => row.length === m.length)).toBe(true);
    // The three finder patterns: top-left corners are dark.
    expect(m[0]![0]).toBe(true);
    expect(m[0]![m.length - 1]).toBe(true);
    expect(m[m.length - 1]![0]).toBe(true);
  });
});

describe('link end states (review)', () => {
  it('a confirmed link whose claim window passed reads "added", not "ended"', async () => {
    const api = fakeApi({
      linkClaim: jest.fn(async () => Promise.reject(new ApiError(410, 'added'))),
    });
    await mount(memoryStore(), api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    let result: string | undefined;
    await act(async () => {
      result = await ctx!.claimLink('l1');
    });
    expect(result).toBe('added');
  });

  it('a 422 from verify is not shown as a name problem (#528 review)', async () => {
    const api = fakeApi({
      linkVerify: jest.fn(async () => Promise.reject(new ApiError(422, 'bad credential'))),
    });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('I have a link code'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code or link'), 'ABCD-EFGH-JKMN');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('The server returned an error (422).');
  });

  it('keeps a still-valid code in the field when the server refuses the name', async () => {
    const api = fakeApi({
      linkOptions: jest.fn(async () => Promise.reject(new ApiError(422, 'bad name'))),
    });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('I have a link code'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code or link'), 'ABCD-EFGH-JKMN');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(screen.getByDisplayValue('ABCD-EFGH-JKMN')).toBeTruthy();
    expect(screen.getByRole('alert')).toHaveTextContent(/letters, numbers/);
  });
});

describe('the signed-in device confirms with the typed number (#233 re-review)', () => {
  const STATUS: LinkStatus = {
    link_id: 'l1',
    status: 'verified',
    device_name: 'Phone',
    match: null,
    expires_at: 'x',
  };

  async function mountLink(linkConfirm: jest.Mock) {
    const api = fakeApi({
      linkStart: jest.fn(async () => ({ link_id: 'l1', code: 'ABCD-EFGH-JKMN', expires_at: 'x' })),
      linkStatus: jest.fn(async () => STATUS),
      linkConfirm,
    });
    await mount(memoryStore(), api, <LinkDevice />);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link a new device' }));
    });
    await waitFor(() => expect(screen.getByLabelText('Number shown on the new device')).toBeTruthy());
    return api;
  }

  it('needs six digits, sends what was typed, and never shows the number', async () => {
    const linkConfirm = jest.fn(async () => undefined);
    await mountLink(linkConfirm);
    const confirm = screen.getByRole('button', { name: 'Confirm new device' });
    expect(confirm).toBeDisabled();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Number shown on the new device'), '482 913');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Confirm new device' }));
    });
    expect(linkConfirm).toHaveBeenCalledWith('l1', '482 913');
    expect(screen.queryByText(/482913/)).toBeNull();
  });

  it('explains a wrong number', async () => {
    const linkConfirm = jest.fn(async () => Promise.reject(new ApiError(400, 'match_wrong')));
    await mountLink(linkConfirm);
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Number shown on the new device'), '000000');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Confirm new device' }));
    });
    expect(screen.getByText(wrongNumberMessage)).toBeTruthy();
  });
});

describe('the link page polls on an interval, not in a render loop (#606)', () => {
  const START = { link_id: 'l1', code: 'ABCD-EFGH-JKMN', expires_at: 'x' };
  const status = (s: LinkStatus['status']): LinkStatus => ({
    link_id: 'l1',
    status: s,
    device_name: 'Phone',
    match: null,
    expires_at: 'x',
  });

  /** Like Settings: a new inline onLinked on every render, and onLinked
   * makes the parent render again. */
  function Parent({ onLinked }: { onLinked: () => void }) {
    const [, setN] = useState(0);
    return (
      <>
        <Button label="rerender" onPress={() => setN((n) => n + 1)} />
        <LinkDevice
          onLinked={() => {
            onLinked();
            setN((n) => n + 1);
          }}
        />
      </>
    );
  }

  async function start(linkStatus: jest.Mock, onLinked = jest.fn()) {
    const api = fakeApi({ linkStart: jest.fn(async () => START), linkStatus });
    await mount(memoryStore(), api, <Parent onLinked={onLinked} />);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link a new device' }));
    });
    return onLinked;
  }

  afterEach(() => {
    jest.useRealTimers();
  });

  it('asks once and calls onLinked once when the link has ended', async () => {
    const linkStatus = jest.fn(async () => status('claimed'));
    const onLinked = await start(linkStatus);
    await waitFor(() => expect(onLinked).toHaveBeenCalled());
    // Give a loop every chance to run.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 200));
    });
    expect(linkStatus).toHaveBeenCalledTimes(1);
    expect(onLinked).toHaveBeenCalledTimes(1);
  });

  it('polls an open link once per POLL_MS however often the parent re-renders', async () => {
    jest.useFakeTimers();
    const linkStatus = jest.fn(async () => status('open'));
    await start(linkStatus);
    await act(async () => {
      await jest.advanceTimersByTimeAsync(0);
    });
    expect(linkStatus).toHaveBeenCalledTimes(1);
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        fireEvent.press(screen.getByRole('button', { name: 'rerender' }));
      });
    }
    expect(linkStatus).toHaveBeenCalledTimes(1);
    await act(async () => {
      await jest.advanceTimersByTimeAsync(POLL_MS * 3);
    });
    expect(linkStatus).toHaveBeenCalledTimes(4);
  });

  it('stops polling when the link ends, even when the parent re-renders', async () => {
    jest.useFakeTimers();
    const linkStatus = jest
      .fn()
      .mockResolvedValueOnce(status('open'))
      .mockResolvedValue(status('expired'));
    await start(linkStatus);
    await act(async () => {
      await jest.advanceTimersByTimeAsync(POLL_MS * 5);
    });
    expect(linkStatus).toHaveBeenCalledTimes(2);
    expect(screen.getByText('The code expired. Start a new link.')).toBeTruthy();
    // The old poll restarted on every new onLinked and asked again at once.
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        fireEvent.press(screen.getByRole('button', { name: 'rerender' }));
      });
    }
    await act(async () => {
      await jest.advanceTimersByTimeAsync(POLL_MS * 3);
    });
    expect(linkStatus).toHaveBeenCalledTimes(2);
  });
});
