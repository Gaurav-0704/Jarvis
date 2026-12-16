import { act, fireEvent, screen } from '@testing-library/react-native';
import { router } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import * as fs from 'node:fs';
import * as path from 'node:path';

import { useEffect } from 'react';
import { Text } from 'react-native';

import { UnauthorizedError } from '@/api/client';
import type { ApiClient, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { refreshBadges } from '@/badges';
import { inBar, MORE, MORE_TABS, TABS } from '@/navigation';

import ActivityScreen from '../app/(tabs)/activity';
import DraftsScreen from '../app/(tabs)/drafts';
import InboxScreen from '../app/(tabs)/inbox';
import EngineeringScreen from '../app/(tabs)/engineering';
import AssistantsScreen from '../app/(tabs)/assistants';
import ApprovalsScreen from '../app/(tabs)/approvals';
import CalendarScreen from '../app/(tabs)/calendar';
import CommitmentsScreen from '../app/(tabs)/commitments';
import DecisionsScreen from '../app/(tabs)/decisions';
import ChatScreen from '../app/(tabs)/chat';
import TodayScreen from '../app/(tabs)/index';
import TabsLayout from '../app/(tabs)/_layout';
import { actsOnOpen, Gate } from '../app/_layout';
import MoreScreen from '../app/(tabs)/more';
import PeopleScreen from '../app/(tabs)/people';
import SettingsScreen from '../app/(tabs)/settings';
import SettingsSectionScreen from '../app/settings/[section]';
import TasksScreen from '../app/(tabs)/tasks';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

const EMPTY = { items: [], next_cursor: null };
const PERIOD = { start: '2026-11-25', spent_usd: '0', limit_usd: '5', remaining_usd: '5' };

let mockBadges: jest.Mock = jest.fn(async () => ({ approvals_waiting: 0 }));

function signedInProvider() {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  // Enough of every screen's data for each tab to render its own content.
  const api = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    chatMessages: jest.fn(async () => EMPTY),
    tasks: jest.fn(async () => EMPTY),
    commitments: jest.fn(async () => EMPTY),
    people: jest.fn(async () => EMPTY),
    approvals: jest.fn(async () => EMPTY),
    decisions: jest.fn(async () => EMPTY),
    activity: jest.fn(async () => EMPTY),
    drafts: jest.fn(async () => EMPTY),
    emails: jest.fn(async () => EMPTY),
    engineeringItems: jest.fn(async () => EMPTY),
    pairings: jest.fn(async () => []),
    peers: jest.fn(async () => []),
    peerMessages: jest.fn(async () => []),
    calendarEvents: jest.fn(async () => []),
    googleStatus: jest.fn(async () => ({ configured: false, connected: false, status: null, receipts: [] })),
    settings: jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: false, time_zone: 'UTC' })),
    devices: jest.fn(async () => []),
    pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
    spend: jest.fn(async () => ({ day: PERIOD, month: PERIOD })),
    latestVerifierEval: jest.fn(async () => null),
    securityReport: jest.fn(async () => Promise.reject(new Error('not in this test'))),
    dailyTask: jest.fn(async () => null),
    badges: (...args: unknown[]) => mockBadges(...args),
  } as unknown as ApiClient;
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <AuthProvider store={store} makeClient={() => api}>
        {children}
      </AuthProvider>
    );
  };
}

async function renderShell(initialUrl = '/chat') {
  await renderRouter(
    {
      '(tabs)/_layout': TabsLayout,
      '(tabs)/index': TodayScreen,
      '(tabs)/chat': ChatScreen,
      '(tabs)/tasks': TasksScreen,
      '(tabs)/commitments': CommitmentsScreen,
      '(tabs)/people': PeopleScreen,
      '(tabs)/approvals': ApprovalsScreen,
      '(tabs)/decisions': DecisionsScreen,
      '(tabs)/drafts': DraftsScreen,
      '(tabs)/inbox': InboxScreen,
      '(tabs)/engineering': EngineeringScreen,
      '(tabs)/assistants': AssistantsScreen,
      '(tabs)/activity': ActivityScreen,
      '(tabs)/calendar': CalendarScreen,
      '(tabs)/settings': SettingsScreen,
      '(tabs)/more': MoreScreen,
      'settings/[section]': SettingsSectionScreen,
    },
    { initialUrl, wrapper: signedInProvider() },
  );
  await act(async () => {});
}

describe('Approvals badge (#390)', () => {
  it('shows how many approvals wait, and says so to screen readers', async () => {
    mockBadges = jest.fn(async () => ({ approvals_waiting: 3 }));
    await renderShell();
    expect(screen.getAllByLabelText('Approvals, 3 waiting').length).toBeGreaterThan(0);
    expect(screen.getByText('3')).toBeTruthy();
  });

  it('refreshes when another tab is opened, and shows nothing at zero', async () => {
    mockBadges = jest
      .fn()
      .mockResolvedValueOnce({ approvals_waiting: 1 })
      .mockResolvedValue({ approvals_waiting: 0 });
    await renderShell();
    expect(screen.getAllByLabelText('Approvals, 1 waiting').length).toBeGreaterThan(0);
    await act(async () => {
      fireEvent.press(screen.getAllByLabelText('Tasks')[0]!);
    });
    await act(async () => {});
    expect(screen.queryAllByLabelText(/waiting/)).toHaveLength(0);
    expect(screen.getAllByLabelText('Approvals').length).toBeGreaterThan(0);
    expect(mockBadges.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('reloads when asked (the wake-up, a decision)', async () => {
    mockBadges = jest
      .fn()
      .mockResolvedValueOnce({ approvals_waiting: 0 })
      .mockResolvedValue({ approvals_waiting: 2 });
    await renderShell();
    expect(screen.queryAllByLabelText(/waiting/)).toHaveLength(0);
    await act(async () => refreshBadges());
    expect(screen.getAllByLabelText('Approvals, 2 waiting').length).toBeGreaterThan(0);
  });

  it('a failed count never breaks the bar', async () => {
    mockBadges = jest.fn(async () => {
      throw new Error('offline');
    });
    await renderShell();
    expect(screen.getAllByLabelText('Approvals').length).toBeGreaterThan(0);
  });
});

describe('tab shell', () => {
  it('defines the tabs in rail order: Today first (Phase 12 D2), Commitments kept for links', () => {
    expect(TABS.map((t) => t.title)).toEqual([
      'Today',
      'Chat',
      'Approvals',
      'Tasks',
      'Inbox',
      'Calendar',
      'People',
      'Drafts',
      'Engineering',
      'Decision Log',
      'Activity',
      'Other assistants',
      'Settings',
      'Commitments',
    ]);
  });

  it('opens on Today, with four tabs plus More on a phone', async () => {
    await renderShell('/');
    expect(screen).toHavePathname('/');
    expect(await screen.findByText('Nothing needs you right now')).toBeTruthy();
    for (const tab of TABS) {
      const shown = screen.queryAllByLabelText(tab.title).length > 0;
      expect([tab.title, shown]).toEqual([tab.title, tab.group === 'bar']);
    }
    expect(screen.getAllByLabelText('More').length).toBeGreaterThan(0);
  });

  it('Chat uses the assistant name', async () => {
    await renderShell('/chat');
    expect(screen.getByText('Chat with Friday')).toBeTruthy();
  });

  it('puts every tab but More and Commitments in the rail on wide screens', () => {
    expect(TABS.filter((tab) => inBar(tab, true)).map((t) => t.name)).not.toContain('commitments');
    expect(TABS.filter((tab) => tab.group !== 'hidden').every((tab) => inBar(tab, true))).toBe(true);
    expect(inBar(MORE, true)).toBe(false);
    expect([...TABS, MORE].filter((tab) => inBar(tab, false)).map((t) => t.title)).toEqual([
      'Today',
      'Chat',
      'Approvals',
      'Tasks',
      'More',
    ]);
  });

  it('a More screen on a phone has Back, which returns to More (#623)', async () => {
    await renderShell('/more');
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Open People'));
    });
    expect(screen).toHavePathname('/people');
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Back' }));
    });
    expect(screen).toHavePathname('/more');
  });

  it('a More screen opened directly still has Back to More (#623)', async () => {
    await renderShell('/settings');
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Back' }));
    });
    expect(screen).toHavePathname('/more');
  });

  it('a link to Commitments opens the Tasks segment', async () => {
    await renderShell('/tasks?show=commitments');
    expect(screen.getByRole('tab', { name: 'Commitments' })).toBeSelected();
  });

  it('follows every Commitments link, on the filter it asks for (#633 review)', async () => {
    await renderShell('/tasks?show=commitments&status=open&at=1');
    const openSelected = () =>
      screen.getAllByRole('tab', { name: 'Open' }).some((tab) => tab.props.accessibilityState?.selected);
    expect(screen.getByRole('tab', { name: 'Commitments' })).toBeSelected();
    expect(openSelected()).toBe(true);
    expect(screen.getByRole('tab', { name: 'Suggested' })).not.toBeSelected();
    // The owner moves on, then follows the same kind of link again.
    await act(async () => {
      fireEvent.press(screen.getByRole('tab', { name: 'All' }));
    });
    expect(screen.queryByRole('tab', { name: 'Suggested' })).toBeNull();
    await act(async () =>
      router.push({ pathname: '/tasks', params: { show: 'commitments', status: 'open', at: '2' } }),
    );
    expect(screen.getByRole('tab', { name: 'Commitments' })).toBeSelected();
    expect(openSelected()).toBe(true);
  });
});

// The iPhone bug (#78): with `href: null` the hidden tabs were hidden as
// routes too, so every item under More opened Chat (or "Unmatched route").
// Each screen's own content must show, not just the path.
const SHOWN: Record<string, string> = {
  people: 'No people yet',
  decisions: 'No decisions logged yet',
  drafts: 'No drafts yet',
  inbox: 'No emails yet',
  engineering: 'No engineering items yet',
  assistants: 'No other assistants yet',
  activity: 'No activity yet',
  calendar: 'Nothing in the next two weeks',
  settings: 'Security & control',
};

describe('More opens every screen it lists (#78)', () => {
  it('names a check for every More item', () => {
    expect(Object.keys(SHOWN).sort()).toEqual(MORE_TABS.map((t) => t.name).sort());
  });

  it.each(MORE_TABS.map((t) => [t.title, t.name]))('opens %s from More', async (title, name) => {
    await renderShell('/more');
    expect(screen).toHavePathname('/more');
    await act(async () => {
      fireEvent.press(screen.getByLabelText(`Open ${title}`));
    });
    expect(screen).toHavePathname(`/${name}`);
    expect(screen.getAllByText(SHOWN[name]!).length).toBeGreaterThan(0);
    expect(screen.queryByText('Chat with Friday')).toBeNull();
  });

  it.each(MORE_TABS.map((t) => [t.name]))('loads /%s directly (a link or a reload)', async (name) => {
    await renderShell(`/${name}`);
    expect(screen).toHavePathname(`/${name}`);
    expect(screen.getAllByText(SHOWN[name]!).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Unmatched Route/i)).toBeNull();
  });
});

describe('Settings groups (Phase 12 D9)', () => {
  it.each([
    ['security', 'Kill switch'],
    ['assistant', 'Assistant name'],
    ['connections', 'Gmail'],
  ])('loads /settings/%s directly (a link or a reload)', async (section, shown) => {
    // Back to Settings is the shared BackButton (backFallback.test, UI smoke).
    await renderShell(`/settings/${section}`);
    expect(screen).toHavePathname(`/settings/${section}`);
    expect(screen.getAllByText(shown).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Unmatched Route/i)).toBeNull();
  });

  it('an empty screen offers the next step (F13): Inbox opens Connections, Drafts opens Chat', async () => {
    await renderShell('/inbox');
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Open Connections' }));
    });
    expect(screen).toHavePathname('/settings/connections');
    await renderShell('/drafts');
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Ask in Chat' }));
    });
    expect(screen).toHavePathname('/chat');
  });

  it('opens Security & control from Settings', async () => {
    await renderShell('/settings');
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Open Security & control'));
    });
    expect(screen).toHavePathname('/settings/security');
    expect(screen.getAllByText('Kill switch').length).toBeGreaterThan(0);
  });
});

describe('no hard-coded assistant name', () => {
  // CLAUDE.md: the assistant name is a user setting. UI code must never
  // contain the default name.
  const roots = ['app', 'src'].map((d) => path.join(__dirname, '..', d));
  const files = roots.flatMap(function walk(dir: string): string[] {
    return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e: fs.Dirent) => {
      const p = path.join(dir, e.name);
      return e.isDirectory() ? walk(p) : /\.(tsx?|jsx?)$/.test(e.name) ? [p] : [];
    });
  });

  it.each(files.map((f) => [path.relative(path.join(__dirname, '..'), f), f]))('%s', (_rel, file) => {
    expect(fs.readFileSync(file as string, 'utf8')).not.toMatch(/jarvis/i);
  });
});

describe('screens load while the session is checked (#384)', () => {
  it('mounts the screens hidden during /auth/me, so their data loads in parallel', async () => {
    let answer: (me: Me) => void = () => undefined;
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    const tasks = jest.fn(async () => EMPTY);
    const api = {
      me: jest.fn(() => new Promise<Me>((resolve) => (answer = resolve))),
      setToken: jest.fn(),
      tasks,
      pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
      checkEmail: jest.fn(async () => ({ started: false })),
    } as unknown as ApiClient;
    function Root() {
      return (
        <AuthProvider store={store} makeClient={() => api}>
          <Gate />
        </AuthProvider>
      );
    }
    await renderRouter(
      { _layout: Root, '(tabs)/_layout': TabsLayout, '(tabs)/tasks': TasksScreen },
      { initialUrl: '/tasks' },
    );
    await act(async () => {});
    // Still checking: a spinner shows, the screens are mounted but hidden,
    // and the Tasks screen has already asked for its data.
    expect(api.me).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('Loading')).toBeTruthy();
    expect(screen.getByTestId('app-screens', { includeHiddenElements: true }).props['aria-hidden']).toBe(
      true,
    );
    expect(tasks).toHaveBeenCalled();
    // Accepted: the same screens show, without loading their data again.
    const asked = tasks.mock.calls.length;
    await act(async () => answer(ME));
    expect(screen.queryByLabelText('Loading')).toBeNull();
    expect(screen.getByTestId('app-screens').props['aria-hidden']).toBe(false);
    expect(tasks).toHaveBeenCalledTimes(asked);
  });

  it('returns to the opened route once a failed check is retried', async () => {
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    const me = jest
      .fn()
      .mockImplementationOnce(async () => Promise.reject(new TypeError('offline')))
      .mockImplementation(async () => ME);
    const api = {
      me,
      setToken: jest.fn(),
      tasks: jest.fn(async () => EMPTY),
      chatMessages: jest.fn(async () => EMPTY),
      pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
      checkEmail: jest.fn(async () => ({ started: false })),
    } as unknown as ApiClient;
    function Root() {
      return (
        <AuthProvider store={store} makeClient={() => api}>
          <Gate />
        </AuthProvider>
      );
    }
    await renderRouter(
      { _layout: Root, '(tabs)/_layout': TabsLayout, '(tabs)/chat': ChatScreen, '(tabs)/tasks': TasksScreen },
      { initialUrl: '/tasks' },
    );
    await act(async () => {});
    const retry = await screen.findByText('Retry');
    await act(async () => fireEvent.press(retry));
    await act(async () => {});
    expect(screen).toHavePathname('/tasks');
    expect(screen.getByTestId('app-screens').props['aria-hidden']).toBe(false);
  });

  it('a 401 during the check ends on sign-in with no screen mounted', async () => {
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    let reject: (e: unknown) => void = () => undefined;
    const tasks = jest.fn(async () => EMPTY);
    const api = {
      me: jest.fn(() => new Promise<Me>((_, no) => (reject = no))),
      setToken: jest.fn(),
      forgetKey: jest.fn(async () => undefined),
      tasks,
      pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
      checkEmail: jest.fn(async () => ({ started: false })),
    } as unknown as ApiClient;
    function Root() {
      return (
        <AuthProvider store={store} makeClient={() => api}>
          <Gate />
        </AuthProvider>
      );
    }
    await renderRouter(
      { _layout: Root, '(tabs)/_layout': TabsLayout, '(tabs)/tasks': TasksScreen },
      { initialUrl: '/tasks' },
    );
    await act(async () => {});
    expect(await screen.findByTestId('app-screens', { includeHiddenElements: true })).toBeTruthy();
    await act(async () => reject(new UnauthorizedError(401, 'unauthorized')));
    // Sign-in, and nothing of the screens is left in the tree, hidden or not.
    expect(await screen.findByText(/passkey/i)).toBeTruthy();
    expect(screen.queryByTestId('app-screens', { includeHiddenElements: true })).toBeNull();
    expect(screen.queryByText('Tasks', { includeHiddenElements: true })).toBeNull();
  });

  it('the Google callback waits for the check, and is sent once after a failed one (#404 review)', async () => {
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    let fail: (e: unknown) => void = () => undefined;
    const me = jest
      .fn()
      .mockImplementationOnce(() => new Promise<Me>((_, no) => (fail = no)))
      .mockImplementation(async () => ME);
    const api = {
      me,
      setToken: jest.fn(),
      pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
      checkEmail: jest.fn(async () => ({ started: false })),
    } as unknown as ApiClient;
    // Stands in for the callback page: it redeems its code when it mounts.
    const redeem = jest.fn();
    function Callback() {
      useEffect(() => redeem(), []);
      return <Text>Connecting Gmail…</Text>;
    }
    function Root() {
      return (
        <AuthProvider store={store} makeClient={() => api}>
          <Gate />
        </AuthProvider>
      );
    }
    await renderRouter(
      { _layout: Root, 'google-callback': Callback },
      { initialUrl: '/google-callback?code=c1&state=s1' },
    );
    await act(async () => {});
    // Checking: the callback isn't mounted, even hidden.
    expect(await screen.findByLabelText('Loading')).toBeTruthy();
    expect(screen.queryByTestId('app-screens', { includeHiddenElements: true })).toBeNull();
    expect(redeem).not.toHaveBeenCalled();
    // The check fails on a blip; Retry signs in and the code is sent once.
    await act(async () => fail(new TypeError('offline')));
    const retry = await screen.findByText('Retry');
    await act(async () => fireEvent.press(retry));
    await act(async () => {});
    expect(screen.getByText('Connecting Gmail…')).toBeTruthy();
    expect(redeem).toHaveBeenCalledTimes(1);
  });

  it('only the callback route acts on open', () => {
    expect(actsOnOpen('/google-callback')).toBe(true);
    expect(actsOnOpen('/google-callback?code=c&state=s')).toBe(true);
    expect(actsOnOpen('/google-callback/')).toBe(true);
    expect(actsOnOpen('/tasks')).toBe(false);
    expect(actsOnOpen('/')).toBe(false);
    expect(actsOnOpen(null)).toBe(false);
  });
});
