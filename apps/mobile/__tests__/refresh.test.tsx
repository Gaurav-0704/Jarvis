/**
 * Screens update without reopening the app (#76): pull-to-refresh that works
 * on the web, reload on focus and on return to the app, open threads that
 * check for new messages, and reload when a new version is deployed.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { NavigationContext } from 'expo-router/react-navigation';
import type { ReactElement } from 'react';
import { AppState, Text, View } from 'react-native';

import type { ApiClient, Me, Message } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { THREAD_POLL_MS, Thread } from '@/chat/Thread';
import {
  bundlesOf,
  CHECK_EVERY_MS,
  newVersionDeployed,
  reloadWhenReady,
  runningBundles,
  versionChecker,
} from '@/refresh/appVersion';
import { PULL_DISTANCE, usePullToRefresh } from '@/refresh/usePullToRefresh';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import type { Paged } from '@/usePaged';
import { usePaged } from '@/usePaged';

jest.mock('expo-router', () => ({ useRouter: () => ({ push: jest.fn() }) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>> = {}) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined), ...api } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

const touch = (pageY: number) => ({ nativeEvent: { touches: [{ pageY }], pageY } });
const scrolled = (y: number) => ({ nativeEvent: { contentOffset: { y } } });

describe('pull to refresh on the web', () => {
  function Pullable({ refresh }: { refresh: () => Promise<void> }) {
    const pull = usePullToRefresh(refresh, false, true);
    return (
      <View testID="list" {...(pull.props as object)}>
        {pull.indicator}
      </View>
    );
  }

  it('refreshes after a pull from the top', async () => {
    const refresh = jest.fn(async () => {});
    await render(<Pullable refresh={refresh} />);
    const list = screen.getByTestId('list');
    await fireEvent(list, 'scroll', scrolled(0));
    await fireEvent(list, 'touchStart', touch(100));
    await fireEvent(list, 'touchMove', touch(100 + PULL_DISTANCE + 5));
    expect(screen.getByText('Release to refresh')).toBeTruthy();
    await fireEvent(list, 'touchEnd');
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('Release to refresh')).toBeNull();
  });

  it('ignores a short pull and a pull that starts mid-list', async () => {
    const refresh = jest.fn(async () => {});
    await render(<Pullable refresh={refresh} />);
    const list = screen.getByTestId('list');
    await fireEvent(list, 'touchStart', touch(100));
    await fireEvent(list, 'touchMove', touch(130));
    expect(screen.getByText('Pull to refresh')).toBeTruthy();
    await fireEvent(list, 'touchEnd');
    await fireEvent(list, 'scroll', scrolled(300));
    await fireEvent(list, 'touchStart', touch(100));
    await fireEvent(list, 'touchMove', touch(400));
    await fireEvent(list, 'touchEnd');
    expect(refresh).not.toHaveBeenCalled();
  });

  it('uses the native RefreshControl off the web', async () => {
    function Native() {
      const pull = usePullToRefresh(async () => {}, false, false);
      return <Text>{pull.props.refreshControl ? 'native' : 'none'}</Text>;
    }
    await render(<Native />);
    expect(screen.getByText('native')).toBeTruthy();
  });
});

describe('refresh on focus and on return to the app', () => {
  type Listener = () => void;
  function fakeNavigation(focused: boolean) {
    const listeners: Record<string, Listener[]> = { focus: [], blur: [] };
    return {
      nav: {
        isFocused: () => focused,
        addListener: (name: string, fn: Listener) => {
          listeners[name]!.push(fn);
          return () => undefined;
        },
      },
      emit: (name: 'focus' | 'blur') => listeners[name]!.forEach((fn) => fn()),
    };
  }

  function Probe({ refresh, every }: { refresh: () => void; every?: number }) {
    useRefreshOnFocus(refresh, { everyMs: every });
    return null;
  }

  it('reloads when the tab is opened again, not when it first mounts', async () => {
    const refresh = jest.fn();
    const { nav, emit } = fakeNavigation(true);
    await render(
      <NavigationContext.Provider value={nav as never}>
        <Probe refresh={refresh} />
      </NavigationContext.Provider>,
    );
    expect(refresh).not.toHaveBeenCalled();
    await act(async () => {
        emit('focus');
      });
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it('reloads when the app comes back, only for the open screen', async () => {
    const listeners: ((s: string) => void)[] = [];
    const spy = jest.spyOn(AppState, 'addEventListener').mockImplementation(((
      _: string,
      fn: (s: string) => void,
    ) => {
      listeners.push(fn);
      return { remove: () => undefined };
    }) as never);
    try {
      const open = jest.fn();
      const hidden = jest.fn();
      const a = fakeNavigation(true);
      const b = fakeNavigation(false);
      await render(
        <>
          <NavigationContext.Provider value={a.nav as never}>
            <Probe refresh={open} />
          </NavigationContext.Provider>
          <NavigationContext.Provider value={b.nav as never}>
            <Probe refresh={hidden} />
          </NavigationContext.Provider>
        </>,
      );
      await act(async () => {
        listeners.forEach((fn) => fn('active'));
      });
      expect(open).toHaveBeenCalledTimes(1);
      expect(hidden).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  });

  it('polls while open and stops when the screen is left', async () => {
    jest.useFakeTimers();
    try {
      const refresh = jest.fn();
      const { nav, emit } = fakeNavigation(true);
      await render(
        <NavigationContext.Provider value={nav as never}>
          <Probe refresh={refresh} every={1000} />
        </NavigationContext.Provider>,
      );
      await act(async () => {
        jest.advanceTimersByTime(2500);
      });
      expect(refresh).toHaveBeenCalledTimes(2);
      await act(async () => {
        emit('blur');
      });
      await act(async () => {
        jest.advanceTimersByTime(5000);
      });
      expect(refresh).toHaveBeenCalledTimes(2);
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('merging the newest page', () => {
  it('keeps older pages and updates messages already shown', async () => {
    let calls = 0;
    const pages = [
      { items: ['b1', 'a1'], next: 'older' },
      { items: ['z1', 'y1'], next: null }, // the older page
      { items: ['c1', 'b2'], next: 'older' }, // the newest page, later: b changed
    ];
    const shown: { list: Paged<string> | null } = { list: null };
    function Probe() {
      const list = usePaged<string, string>(
        'k',
        async () => pages[calls++]!,
        (s) => s[0]!,
      );
      shown.list = list;
      return <Text>{list.items.join(',')}</Text>;
    }
    await mount(<Probe />);
    await act(async () => {
      await shown.list!.loadMore();
    });
    expect(screen.getByText('b1,a1,z1,y1')).toBeTruthy();
    await act(async () => {
      await shown.list!.refreshTop();
    });
    expect(screen.getByText('c1,b2,a1,z1,y1')).toBeTruthy();
  });
});

describe('an open thread checks for new messages', () => {
  it('shows a result that arrives in the background', async () => {
    jest.useFakeTimers();
    try {
      const mine: Message = {
        id: 'm1',
        task_id: 't1',
        role: 'user',
        body: 'Remind me to call Niha',
        created_at: '2026-11-25T22:57:42Z',
      };
      const result: Message = { ...mine, id: 'm2', role: 'assistant', body: 'Suggestions…' };
      const load = jest
        .fn()
        .mockResolvedValueOnce({ items: [mine], next_cursor: null })
        .mockResolvedValue({ items: [result, mine], next_cursor: null });
      await mount(<Thread threadKey="t" load={load} send={jest.fn()} emptyTitle="Empty" />);
      await act(async () => {});
      expect(screen.queryByText('Suggestions…')).toBeNull();
      await act(async () => {
        jest.advanceTimersByTime(THREAD_POLL_MS);
      });
      expect(screen.getByText('Suggestions…')).toBeTruthy();
      expect(screen.getByText('Remind me to call Niha')).toBeTruthy();
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('a new deploy is picked up', () => {
  const js = (name: string) => `/app/_expo/static/js/web/${name}.js`;
  const OLD = [js('__expo-metro-runtime-97703ae02682710149335928b974f18d'), js('__common-80ce1c7ae62153b5a5fdfd1fed5fcb65'), js('entry-52fb5950c44a621b790b98bf408a71e9')];
  // Only the common chunk changed: still a new version.
  const NEW = [OLD[0]!, js('__common-dab392f87f2d3fb9b211082e7efa0a60'), OLD[2]!];
  const shell = (srcs: string[]) =>
    `<html>${srcs.map((s) => `<script src="${s}" defer></script>`).join('')}</html>`;
  const serve = (html: string, ok = true) => jest.fn(async () => ({ ok, text: async () => html }));
  const asFetch = (f: jest.Mock) => f as unknown as typeof fetch;
  const RUNNING = shell(OLD);

  it('reads the bundles from the shell and from the running page', () => {
    const strip = (p: string) => p.slice('/app'.length);
    const want = OLD.map(strip).sort().join(' ');
    expect(bundlesOf(shell(OLD))).toBe(want);
    expect(bundlesOf('<html></html>')).toBeNull();
    const doc = { scripts: [{ src: 'https://x/other.js' }, ...OLD.map((p) => ({ src: `https://x${p}` }))] };
    expect(runningBundles(doc as unknown as Document)).toBe(want);
  });

  it('says changed bundles are new, and nothing else is', async () => {
    expect(await newVersionDeployed(RUNNING, asFetch(serve(shell(NEW))))).toBe(true);
    expect(await newVersionDeployed(RUNNING, asFetch(serve(shell(OLD))))).toBe(false);
    expect(await newVersionDeployed(RUNNING, asFetch(serve('', false)))).toBe(false);
    const offline = jest.fn(async () => {
      throw new TypeError('offline');
    });
    expect(await newVersionDeployed(RUNNING, asFetch(offline))).toBe(false);
    // The dev server has no hashed bundles: never reload.
    expect(await newVersionDeployed(null, asFetch(serve(shell(NEW))))).toBe(false);
  });

  it('reloads once a new version is live, checking at most every 30 s', async () => {
    let clock = 0;
    const fetcher = serve(shell(OLD));
    const reload = jest.fn();
    const check = versionChecker(RUNNING, reload, asFetch(fetcher), () => clock);
    await check();
    clock += CHECK_EVERY_MS - 1;
    await check(); // throttled
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(reload).not.toHaveBeenCalled();
    fetcher.mockImplementation(async () => ({ ok: true, text: async () => shell(NEW) }));
    clock += 1;
    await check();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[1]).toEqual(['/', { cache: 'no-store', credentials: 'omit' }]);
  });
});

describe('reload into a new deploy once the service worker holds it (#407 review)', () => {
  /** A worker that answers `prepare-update` on the port it is given. */
  function worker(answer: { ready: boolean } | null) {
    const posted: unknown[] = [];
    return {
      posted,
      container: {
        controller: {
          postMessage(message: unknown, transfer: Transferable[]) {
            posted.push(message);
            if (answer) (transfer[0] as MessagePort).postMessage(answer);
          },
        },
      },
    };
  }

  it('without a service worker, reloads at once', async () => {
    const reload = jest.fn();
    await expect(reloadWhenReady(reload, { controller: null })).resolves.toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('asks the worker to store the build, and reloads once it is ready', async () => {
    const reload = jest.fn();
    const w = worker({ ready: true });
    await expect(reloadWhenReady(reload, w.container)).resolves.toBe(true);
    expect(w.posted).toEqual([{ type: 'prepare-update' }]);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('does not reload while the core is unreachable', async () => {
    const reload = jest.fn();
    const answer = { ready: false, reason: 'unreachable' };
    await expect(reloadWhenReady(reload, worker(answer).container)).resolves.toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it("reloads when the core answered but the worker can't store the build (#407 final review)", async () => {
    // Online, the reload gets the new build from the network; staying on
    // the old one would ask again on every return.
    const reload = jest.fn();
    const answer = { ready: false, reason: 'cannot-store' };
    await expect(reloadWhenReady(reload, worker(answer).container)).resolves.toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('does not reload when the worker never answers', async () => {
    const reload = jest.fn();
    await expect(reloadWhenReady(reload, worker(null).container, 50)).resolves.toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
});
