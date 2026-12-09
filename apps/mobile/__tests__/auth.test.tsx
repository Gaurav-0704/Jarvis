import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { Text } from 'react-native';

import { ApiClient, ApiError, ClockSkewError, StepUpRequiredError, UnauthorizedError } from '@/api/client';
import type { Me } from '@/api/client';
import { AuthProvider, useAuth } from '@/auth/AuthContext';
import type { AuthContextValue } from '@/auth/AuthContext';
import { SignInScreen } from '@/auth/SignInScreen';
import type { TokenStore } from '@/auth/tokenStore';

const ME: Me = { user_id: 'u1', display_name: 'Gaurav', assistant_name: 'Friday', device_id: 'd1' };

function memoryStore(initial: string | null = null): TokenStore & { value: string | null } {
  const s = {
    value: initial,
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
  const ceremony = { challenge_id: 'c1', options: { challenge: 'AQ' } };
  const session = { token: 'jvs_new', expires_at: 'x', user_id: 'u1', device_id: 'd1' };
  const api = {
    loginOptions: jest.fn(async () => ceremony),
    loginVerify: jest.fn(async () => session),
    registerOptions: jest.fn(async () => ceremony),
    registerVerify: jest.fn(async () => session),
    recoverOptions: jest.fn(async () => ceremony),
    recoverVerify: jest.fn(async () => session),
    me: jest.fn(async () => ME),
    logout: jest.fn(async () => undefined),
    stepUpOptions: jest.fn(async () => ceremony),
    stepUpVerify: jest.fn(async () => undefined),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...overrides,
  };
  return api as unknown as ApiClient & typeof api;
}

const passkeys = { create: jest.fn(async () => ({ id: 'new' })), get: jest.fn(async () => ({ id: 'cred' })) };

let ctx: AuthContextValue;
function Probe() {
  ctx = useAuth();
  const s = ctx.state;
  return <Text testID="state">{s.status === 'signedIn' ? `in:${s.me.assistant_name}` : s.status}</Text>;
}

function mount(store: TokenStore, api: ApiClient, child = <Probe />) {
  return render(
    <AuthProvider store={store} passkeys={passkeys} makeClient={() => api}>
      {child}
    </AuthProvider>,
  );
}

describe('AuthProvider', () => {
  it('starts signed out without a stored token', async () => {
    await mount(memoryStore(), fakeApi());
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
  });

  it('restores a stored session and shows the assistant name from the server', async () => {
    await mount(memoryStore('jvs_saved'), fakeApi());
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Friday'));
  });

  it('says a saved session is being checked while /auth/me is in flight (#384)', async () => {
    let answer: (me: Me) => void = () => undefined;
    const api = fakeApi({ me: jest.fn(() => new Promise<Me>((resolve) => (answer = resolve))) });
    await mount(memoryStore('jvs_saved'), api);
    await waitFor(() => expect(ctx.state).toEqual({ status: 'loading', resuming: true }));
    expect(api.setToken).toHaveBeenCalledWith('jvs_saved');
    await act(async () => answer(ME));
    expect(screen.getByTestId('state')).toHaveTextContent('in:Friday');
  });

  it('a first load without a saved session is never "resuming"', async () => {
    const seen: unknown[] = [];
    function Watch() {
      seen.push(useAuth().state);
      return null;
    }
    await mount(memoryStore(), fakeApi(), <Watch />);
    await waitFor(() => expect(seen.at(-1)).toEqual({ status: 'signedOut' }));
    expect(seen.some((s) => (s as { resuming?: boolean }).resuming)).toBe(false);
  });

  it('clears a stored token the server rejects', async () => {
    const store = memoryStore('jvs_stale');
    const api = fakeApi({ me: jest.fn(async () => Promise.reject(new UnauthorizedError(401, 'unauthorized'))) });
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    expect(store.value).toBeNull();
  });

  it('keeps the session when the server is unreachable at startup', async () => {
    const store = memoryStore('jvs_saved');
    const api = fakeApi({ me: jest.fn(async () => Promise.reject(new TypeError('Failed to fetch'))) });
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('unreachable'));
    expect(store.value).toBe('jvs_saved');
  });

  it('keeps the session and says the clock is wrong on a clock 401 (#113)', async () => {
    const store = memoryStore('jvs_saved');
    const api = fakeApi({ me: jest.fn(async () => Promise.reject(new ClockSkewError())) });
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('clockWrong'));
    expect(store.value).toBe('jvs_saved');
  });

  it('signs in with a passkey and stores the token', async () => {
    const store = memoryStore();
    const api = fakeApi();
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    await act(() => ctx.signIn());
    expect(passkeys.get).toHaveBeenCalledWith({ challenge: 'AQ' });
    expect(api.loginVerify).toHaveBeenCalledWith('c1', { id: 'cred' }, false); // a browser tab: not kept by default
    expect(store.value).toBe('jvs_new');
    expect(screen.getByTestId('state')).toHaveTextContent('in:Friday');
  });

  it('registers the first owner without storing the bootstrap token', async () => {
    const store = memoryStore();
    const api = fakeApi();
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    await act(() => ctx.register({ bootstrapToken: 'boot', displayName: 'Gaurav', deviceName: 'Laptop' }));
    expect(api.registerOptions).toHaveBeenCalledWith('boot', 'Gaurav', 'Laptop');
    expect(api.registerVerify).toHaveBeenCalledWith('boot', 'c1', { id: 'new' }, false);
    expect(store.value).toBe('jvs_new');
  });

  it('signs out even if the server call fails', async () => {
    const store = memoryStore('jvs_saved');
    const api = fakeApi({ logout: jest.fn(async () => Promise.reject(new Error('offline'))) });
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Friday'));
    await act(() => ctx.signOut());
    expect(store.value).toBeNull();
    expect(screen.getByTestId('state')).toHaveTextContent('signedOut');
  });

  it('call() runs a step-up on step_up_required and retries once', async () => {
    const api = fakeApi();
    await mount(memoryStore('jvs_saved'), api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Friday'));
    const action = jest
      .fn()
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce('ok');
    let out: unknown;
    await act(async () => {
      out = await ctx.call(action);
    });
    expect(out).toBe('ok');
    expect(api.stepUpVerify).toHaveBeenCalledWith('c1', { id: 'cred' });
  });

  it('call() returns to sign-in on 401', async () => {
    const store = memoryStore('jvs_saved');
    await mount(store, fakeApi());
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Friday'));
    await act(() =>
      ctx.call(async () => Promise.reject(new UnauthorizedError(401, 'unauthorized'))).catch(() => undefined),
    );
    expect(store.value).toBeNull();
    expect(screen.getByTestId('state')).toHaveTextContent('signedOut');
  });
});

describe('SignInScreen', () => {
  it('explains when passkeys are unsupported', async () => {
    await mount(memoryStore(), fakeApi(), <SignInScreen supported={false} />);
    expect(screen.getByText(/doesn't support passkeys/)).toBeTruthy();
  });

  it('shows a readable error when the passkey is rejected', async () => {
    const api = fakeApi({ loginVerify: jest.fn(async () => Promise.reject(new UnauthorizedError(401, 'unauthorized'))) });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('Sign in with a passkey'));
    });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/not accepted/));
  });

  it('sign-in keeps the browser message for an InvalidStateError (a pending request, #529)', async () => {
    passkeys.get.mockRejectedValueOnce(new DOMException('A request is already pending.', 'InvalidStateError'));
    await mount(memoryStore(), fakeApi(), <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('Sign in with a passkey'));
    });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('A request is already pending.'));
  });

  it('setup on a device that already has a passkey says to sign in instead (#529)', async () => {
    passkeys.create.mockRejectedValueOnce(
      new DOMException('The object is in an invalid state.', 'InvalidStateError'),
    );
    await mount(memoryStore(), fakeApi(), <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('First-time setup'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Setup token'), 'boot');
      fireEvent.changeText(screen.getByLabelText('Your name'), 'Gaurav');
      fireEvent.changeText(screen.getByLabelText('Device name'), 'Laptop');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Create passkey' }));
    });
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        'This device already has a passkey for this account. Sign in instead.',
      ),
    );
  });

  it('keeps setup disabled until all fields are filled, and masks the token', async () => {
    await mount(memoryStore(), fakeApi(), <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('First-time setup'));
    });
    expect(screen.getByLabelText('Setup token').props.secureTextEntry).toBe(true);
    expect(screen.getByRole('button', { name: 'Create passkey' })).toBeDisabled();
  });
});

describe('recovery with a one-time code (#16)', () => {
  it('spends the code, creates a passkey and signs in', async () => {
    const store = memoryStore();
    const api = fakeApi();
    await mount(store, api);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    await act(async () => {
      await ctx.recover({ code: 'abcd-efgh-jkmn-pqrs-tvwx', deviceName: 'Phone' });
    });
    expect(api.recoverOptions).toHaveBeenCalledWith('abcd-efgh-jkmn-pqrs-tvwx', 'Phone');
    expect(passkeys.create).toHaveBeenCalledWith({ challenge: 'AQ' });
    expect(api.recoverVerify).toHaveBeenCalledWith('c1', { id: 'new' });
    expect(store.value).toBe('jvs_new');
    expect(screen.getByTestId('state')).toHaveTextContent('in:Friday');
  });

  it('the sign-in screen offers recovery and clears the code after use', async () => {
    const api = fakeApi({
      recoverOptions: jest.fn(async () => Promise.reject(new UnauthorizedError(401, 'unauthorized'))),
    });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('Use a recovery code'));
    });
    const button = screen.getByRole('button', { name: 'Recover and create passkey' });
    expect(button).toBeDisabled();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Recovery code'), 'AAAA-AAAA-AAAA-AAAA-AAAA');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Recover and create passkey' }));
    });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Each code works once/));
    expect(screen.getByLabelText('Recovery code').props.value).toBe('');
    expect(screen.getByLabelText('Recovery code').props.secureTextEntry).toBeFalsy();
  });

  it('says to wait when rate limited', async () => {
    const api = fakeApi({
      recoverOptions: jest.fn(async () => Promise.reject(new ApiError(429, 'too many requests'))),
    });
    await mount(memoryStore(), api, <SignInScreen supported />);
    await act(async () => {
      fireEvent.press(screen.getByText('Use a recovery code'));
    });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Recovery code'), 'AAAA-AAAA-AAAA-AAAA-AAAA');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Recover and create passkey' }));
    });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Too many tries/));
  });
});

describe('web: the saved session is checked as the app loads (#384)', () => {
  /** AuthContext loaded as on web, with a saved token and a fake client. */
  function loadAsWeb(meCall: jest.Mock) {
    /* eslint-disable @typescript-eslint/no-require-imports */
    const React = require('react');
    const RN = require('react-native');
    /* eslint-enable @typescript-eslint/no-require-imports */
    const made: { me: jest.Mock; setToken: jest.Mock }[] = [];
    // react-native as on web, for this module only: the test's own React and
    // react-native objects, with Platform.OS 'web'.
    const web = Object.create(RN, {
      Platform: { value: Object.assign(Object.create(RN.Platform), { OS: 'web' }) },
    });
    let mod!: typeof import('@/auth/AuthContext');
    let client!: typeof import('@/api/client');
    jest.isolateModules(() => {
      jest.doMock('react', () => React);
      jest.doMock('react-native', () => web);
      jest.doMock('@/auth/tokenStore', () => ({
        tokenStore: { load: async () => 'jvs_saved', save: async () => {}, clear: async () => {} },
      }));
      jest.doMock('@/api/dpop', () => ({ defaultProver: () => null }));
      jest.doMock('@/api/client', () => {
        client = jest.requireActual('@/api/client');
        class FakeClient {
          me = meCall;
          setToken = jest.fn();
          forgetKey = jest.fn(async () => undefined);
          constructor() {
            made.push(this);
          }
        }
        return { ...client, ApiClient: FakeClient };
      });
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      mod = require('@/auth/AuthContext');
    });
    return { mod, made, client };
  }

  function State({ use }: { use: () => AuthContextValue }) {
    const s = use().state;
    return <Text testID="state">{s.status === 'signedIn' ? `in:${s.me.assistant_name}` : s.status}</Text>;
  }

  it('asks /auth/me before the first render, and the provider uses that answer', async () => {
    const meCall = jest.fn(async () => ME);
    const { mod, made } = loadAsWeb(meCall);
    await act(async () => {});
    // Already asked, with the saved token, before anything rendered.
    expect(made).toHaveLength(1);
    expect(made[0]!.setToken).toHaveBeenCalledWith('jvs_saved');
    expect(meCall).toHaveBeenCalledTimes(1);
    render(
      <mod.AuthProvider passkeys={passkeys}>
        <State use={mod.useAuth} />
      </mod.AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Friday'));
    // The provider adopted the early client and answer: no second client or call.
    expect(made).toHaveLength(1);
    expect(meCall).toHaveBeenCalledTimes(1);
  });

  it('a 401 on the early check signs out', async () => {
    const meCall = jest.fn();
    const { mod, client } = loadAsWeb(meCall);
    // The module's own error class, so the provider recognises the 401. The
    // early check calls me() only after the token loads, so this is in time.
    meCall.mockImplementation(async () => Promise.reject(new client.UnauthorizedError(401, 'unauthorized')));
    render(
      <mod.AuthProvider passkeys={passkeys}>
        <State use={mod.useAuth} />
      </mod.AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('signedOut'));
    expect(meCall).toHaveBeenCalledTimes(1);
  });

  it('a provider with test seams never takes the early answer', async () => {
    const meCall = jest.fn(async () => ME);
    const { mod } = loadAsWeb(meCall);
    const own = fakeApi({ me: jest.fn(async () => ({ ...ME, assistant_name: 'Own' })) });
    render(
      <mod.AuthProvider store={memoryStore('jvs_other')} passkeys={passkeys} makeClient={() => own}>
        <State use={mod.useAuth} />
      </mod.AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('in:Own'));
    expect(own.me).toHaveBeenCalledTimes(1);
  });
});
