import { act, fireEvent, screen } from '@testing-library/react-native';
import { renderRouter } from 'expo-router/testing-library';
import * as fs from 'node:fs';
import * as path from 'node:path';

import type { ApiClient, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { refreshBadges } from '@/badges';
import { inBar, MORE, MORE_TABS, TABS } from '@/navigation';

import ActivityScreen from '../app/(tabs)/activity';
import DraftsScreen from '../app/(tabs)/drafts';
import InboxScreen from '../app/(tabs)/inbox';
import EngineeringScreen from '../app/(tabs)/engineering';
import ApprovalsScreen from '../app/(tabs)/approvals';
import CalendarScreen from '../app/(tabs)/calendar';
import CommitmentsScreen from '../app/(tabs)/commitments';
import DecisionsScreen from '../app/(tabs)/decisions';
import ChatScreen from '../app/(tabs)/index';
import TabsLayout from '../app/(tabs)/_layout';
import MoreScreen from '../app/(tabs)/more';
import PeopleScreen from '../app/(tabs)/people';
import SettingsScreen from '../app/(tabs)/settings';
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
    calendarEvents: jest.fn(async () => []),
    settings: jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: false, time_zone: 'UTC' })),
    devices: jest.fn(async () => []),
    pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
    spend: jest.fn(async () => ({ day: PERIOD, month: PERIOD })),
    latestVerifierEval: jest.fn(async () => null),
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

async function renderShell(initialUrl = '/') {
  await renderRouter(
    {
      '(tabs)/_layout': TabsLayout,
      '(tabs)/index': ChatScreen,
      '(tabs)/tasks': TasksScreen,
      '(tabs)/commitments': CommitmentsScreen,
      '(tabs)/people': PeopleScreen,
      '(tabs)/approvals': ApprovalsScreen,
      '(tabs)/decisions': DecisionsScreen,
      '(tabs)/drafts': DraftsScreen,
      '(tabs)/inbox': InboxScreen,
      '(tabs)/engineering': EngineeringScreen,
      '(tabs)/activity': ActivityScreen,
      '(tabs)/calendar': CalendarScreen,
      '(tabs)/settings': SettingsScreen,
      '(tabs)/more': MoreScreen,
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
    mockBadges = jest.fn().mockResolvedValueOnce({ approvals_waiting: 1 }).mockResolvedValue({ approvals_waiting: 0 });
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
    mockBadges = jest.fn().mockResolvedValueOnce({ approvals_waiting: 0 }).mockResolvedValue({ approvals_waiting: 2 });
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
  it('defines the tabs from the brief, plus Commitments, People, Inbox and Drafts, in order', () => {
    expect(TABS.map((t) => t.title)).toEqual([
      'Chat',
      'Tasks',
      'Approvals',
      'Commitments',
      'People',
      'Inbox',
      'Decision Log',
      'Drafts',
      'Engineering',
      'Activity',
      'Calendar',
      'Settings',
    ]);
  });

  it('shows four tabs plus More on a phone and uses the assistant name', async () => {
    await renderShell();
    for (const tab of TABS) {
      const inBar = screen.queryAllByLabelText(tab.title).length > 0;
      expect([tab.title, inBar]).toEqual([tab.title, tab.phone]);
    }
    expect(screen.getAllByLabelText('More').length).toBeGreaterThan(0);
    expect(screen.getByText('Chat with Friday')).toBeTruthy();
  });

  it('puts every tab but More in the bar on wide screens', () => {
    expect(TABS.every((tab) => inBar(tab, true))).toBe(true);
    expect(inBar(MORE, true)).toBe(false);
    expect([...TABS, MORE].filter((tab) => inBar(tab, false)).map((t) => t.title)).toEqual([
      'Chat',
      'Tasks',
      'Approvals',
      'Commitments',
      'More',
    ]);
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
  activity: 'No activity yet',
  calendar: 'Nothing in the next two weeks',
  settings: 'Assistant name',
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

  it.each(files.map((f) => [path.relative(path.join(__dirname, '..'), f), f]))(
    '%s',
    (_rel, file) => {
      expect(fs.readFileSync(file as string, 'utf8')).not.toMatch(/jarvis/i);
    },
  );
});
