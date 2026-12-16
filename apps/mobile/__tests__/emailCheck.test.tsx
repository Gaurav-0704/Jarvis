/** Check email when the app opens (#349). */
import { act, render, screen } from '@testing-library/react-native';
import { AppState } from 'react-native';
import type { AppStateStatus } from 'react-native';

import type { ApiClient, EmailCheck } from '@/api/client';
import {
  CHECKING_TEXT,
  checkedText,
  checkOnce,
  EmailCheckBanner,
  EmailCheckStatus,
  GIVE_UP_MS,
  POLL_MS,
  useEmailCheckOnOpen,
} from '@/google/emailCheck';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';

const busy: EmailCheck = { result: 'checking', checking: true };
const idle: EmailCheck = { result: 'idle', checking: false };

function fakeCall(api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  return (<T,>(fn: (a: ApiClient) => Promise<T>) => fn(api as unknown as ApiClient)) as <T>(
    fn: (a: ApiClient) => Promise<T>,
  ) => Promise<T>;
}

/** A screen that reloads after a check (outside a navigator it counts as open). */
function Screen({ load }: { load: () => void }) {
  useRefreshOnFocus(load, { afterEmailCheck: true });
  return null;
}

describe('one check', () => {
  it('waits while the server is checking, then reloads the open screen', async () => {
    const checkEmail = jest.fn(async () => busy);
    const emailCheckStatus = jest.fn().mockResolvedValueOnce(busy).mockResolvedValueOnce(idle);
    const shown: boolean[] = [];
    const load = jest.fn();
    await render(<Screen load={load} />);
    const done = await checkOnce(
      fakeCall({ checkEmail, emailCheckStatus }),
      (on) => shown.push(on),
      async () => undefined,
    );
    expect(done).toBe(true);
    expect(emailCheckStatus).toHaveBeenCalledTimes(2);
    expect(shown).toEqual([true, false]);
    expect(load).toHaveBeenCalledTimes(1);
  });

  it('shows nothing and reloads nothing when the server says recently checked', async () => {
    const checkEmail = jest.fn(async (): Promise<EmailCheck> => ({
      result: 'recently_checked',
      checking: false,
    }));
    const emailCheckStatus = jest.fn();
    const shown: boolean[] = [];
    const load = jest.fn();
    await render(<Screen load={load} />);
    expect(await checkOnce(fakeCall({ checkEmail, emailCheckStatus }), (on) => shown.push(on))).toBe(false);
    expect(emailCheckStatus).not.toHaveBeenCalled();
    expect(shown).toEqual([]);
    expect(load).not.toHaveBeenCalled();
  });

  it('gives up after a while and clears the strip', async () => {
    let clock = 0;
    const shown: boolean[] = [];
    const done = await checkOnce(
      fakeCall({ checkEmail: jest.fn(async () => busy), emailCheckStatus: jest.fn(async () => busy) }),
      (on) => shown.push(on),
      async (ms) => {
        clock += ms;
      },
      () => clock,
    );
    expect(done).toBe(false);
    expect(clock).toBeGreaterThanOrEqual(GIVE_UP_MS);
    expect(clock).toBeLessThan(GIVE_UP_MS + 2 * POLL_MS);
    expect(shown).toEqual([true, false]);
  });
});

describe('on open and on return to the foreground', () => {
  let listeners: ((s: AppStateStatus) => void)[] = [];
  beforeEach(() => {
    listeners = [];
    jest.spyOn(AppState, 'addEventListener').mockImplementation((_type, fn) => {
      listeners.push(fn as (s: AppStateStatus) => void);
      return { remove: jest.fn() } as never;
    });
  });
  afterEach(() => jest.restoreAllMocks());

  function Probe({ call, owner }: { call: ReturnType<typeof fakeCall>; owner: string | null }) {
    return <EmailCheckBanner checking={useEmailCheckOnOpen(call, owner)} />;
  }

  it('asks once on open, again when the app comes back, never when signed out', async () => {
    const checkEmail = jest.fn(async (): Promise<EmailCheck> => ({
      result: 'recently_checked',
      checking: false,
    }));
    const call = fakeCall({ checkEmail });
    const view = await render(<Probe call={call} owner={null} />);
    expect(checkEmail).not.toHaveBeenCalled();
    await view.rerender(<Probe call={call} owner="u1" />);
    await act(async () => undefined);
    expect(checkEmail).toHaveBeenCalledTimes(1);
    await act(async () => {
      for (const fn of listeners) fn('active');
    });
    expect(checkEmail).toHaveBeenCalledTimes(2);
  });

  it('shows "Checking email…" while the server is checking', async () => {
    jest.useFakeTimers();
    try {
      const call = fakeCall({
        checkEmail: jest.fn(async () => busy),
        emailCheckStatus: jest.fn(async () => idle),
      });
      await render(<Probe call={call} owner="u1" />);
      await act(async () => undefined);
      expect(screen.getByText(CHECKING_TEXT)).toBeTruthy();
      await act(async () => {
        jest.advanceTimersByTime(POLL_MS);
      });
      expect(screen.queryByText(CHECKING_TEXT)).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('signing out during a check', () => {
  it('clears the strip, and the next sign-in starts clean', async () => {
    jest.useFakeTimers();
    try {
      const checkEmail = jest
        .fn<Promise<EmailCheck>, []>()
        .mockResolvedValueOnce(busy)
        .mockResolvedValue({ result: 'recently_checked', checking: false });
      const call = fakeCall({ checkEmail, emailCheckStatus: jest.fn(async () => busy) });
      function Probe({ owner }: { owner: string | null }) {
        return <EmailCheckBanner checking={useEmailCheckOnOpen(call, owner)} />;
      }
      const view = await render(<Probe owner="u1" />);
      await act(async () => undefined);
      expect(screen.getByText(CHECKING_TEXT)).toBeTruthy();
      await view.rerender(<Probe owner={null} />);
      expect(screen.queryByText(CHECKING_TEXT)).toBeNull();
      await view.rerender(<Probe owner="u1" />);
      await act(async () => undefined);
      expect(checkEmail).toHaveBeenCalledTimes(2); // not blocked by the old loop
      expect(screen.queryByText(CHECKING_TEXT)).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('the tab header line (#628)', () => {
  it('stays quiet while a check runs, then says when email was last checked', async () => {
    let done = false;
    const call = jest.fn(async (fn: (api: unknown) => Promise<unknown>) =>
      fn({
        checkEmail: async () => ({ checking: true }),
        emailCheckStatus: async () => ({ checking: !done }),
      }),
    );
    await render(<EmailCheckStatus />);
    expect(screen.queryByText(/Email checked/)).toBeNull();
    expect(screen.queryByText(CHECKING_TEXT)).toBeNull();
    const run = checkOnce(
      call as never,
      () => undefined,
      async () => {
        done = true;
      },
    );
    await act(async () => {
      await run;
    });
    expect(screen.getByText(/^Email checked /)).toBeTruthy();
    expect(checkedText(new Date(2026, 11, 15, 13, 56))).toMatch(/^Email checked 1:56/);
  });
});
