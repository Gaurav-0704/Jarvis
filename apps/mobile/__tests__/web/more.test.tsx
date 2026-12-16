/**
 * The web build (the iPhone Home Screen app), at phone width: every item under
 * More opens its own screen, from More and as a direct link (#78). Runs with
 * the jest-expo web preset (react-native-web), like the exported app.
 */
import { ExpoRoot } from 'expo-router';
import { getRouteInfoFromState } from 'expo-router/build/global-state/getRouteInfoFromState';
import { navigationRef } from 'expo-router/build/global-state/navigationRef';
import { getMockContext } from 'expo-router/build/testing-library/mock-config';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import type { Root } from 'react-dom/client';
import { Platform } from 'react-native';

import type { ApiClient, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { MORE_TABS, TABS } from '@/navigation';

import ActivityScreen from '../../app/(tabs)/activity';
import DraftsScreen from '../../app/(tabs)/drafts';
import InboxScreen from '../../app/(tabs)/inbox';
import EngineeringScreen from '../../app/(tabs)/engineering';
import AssistantsScreen from '../../app/(tabs)/assistants';
import ApprovalsScreen from '../../app/(tabs)/approvals';
import CalendarScreen from '../../app/(tabs)/calendar';
import CommitmentsScreen from '../../app/(tabs)/commitments';
import DecisionsScreen from '../../app/(tabs)/decisions';
import ChatScreen from '../../app/(tabs)/chat';
import TodayScreen from '../../app/(tabs)/index';
import TabsLayout from '../../app/(tabs)/_layout';
import MoreScreen from '../../app/(tabs)/more';
import PeopleScreen from '../../app/(tabs)/people';
import SettingsScreen from '../../app/(tabs)/settings';
import TasksScreen from '../../app/(tabs)/tasks';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const EMPTY = { items: [], next_cursor: null };
const PERIOD = { start: '2026-11-25', spent_usd: '0', limit_usd: '5', remaining_usd: '5' };

function Wrapper({ children }: { children: React.ReactNode }) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const api = {
    me: async () => ME,
    setToken: () => {},
    newKey: async () => undefined,
    forgetKey: async () => undefined,
    chatMessages: async () => EMPTY,
    tasks: async () => EMPTY,
    commitments: async () => EMPTY,
    people: async () => EMPTY,
    approvals: async () => EMPTY,
    decisions: async () => EMPTY,
    activity: async () => EMPTY,
    drafts: async () => EMPTY,
    emails: async () => EMPTY,
    engineeringItems: async () => EMPTY,
    pairings: async () => [],
    peers: async () => [],
    peerMessages: async () => [],
    calendarEvents: async () => [],
    securityReport: async () => Promise.reject(new Error('not in this test')),
    dailyTask: async () => null,
    settings: async () => ({ assistant_name: 'Friday', kill_switch: false, time_zone: 'UTC' }),
    devices: async () => [],
    pushConfig: async () => ({ public_key: null, subscribed: false }),
    spend: async () => ({ day: PERIOD, month: PERIOD }),
    latestVerifierEval: async () => null,
    outbound: async () => ({ stopped: false }),
    googleStatus: async () => ({
      configured: false,
      connected: false,
      status: null,
      account: null,
      last_sync_at: null,
      last_sync_outcome: null,
      emails: 0,
      open_items: 0,
      receipts: [],
    }),
  } as unknown as ApiClient;
  return (
    <AuthProvider store={store} makeClient={() => api}>
      {children}
    </AuthProvider>
  );
}

// react-dom into jsdom, the way the exported web app renders (React Native
// Testing Library can't render react-native-web's DOM elements).
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
// jsdom has no layout; react-native-web asks for one through ResizeObserver.
class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= NoResize;
process.env.EXPO_ROUTER_IMPORT_MODE = 'sync';
// Served under /app like staging. The router strips this prefix from in-app
// paths, which is what turned /approvals into /rovals (#81).
process.env.EXPO_BASE_URL = '/app';
const BASE = '/app';
let root: Root | null = null;
let host: HTMLElement | null = null;

afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  root = null;
});

const ROUTES = {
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
};

async function renderApp(initialUrl: string) {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <Wrapper>
        <ExpoRoot context={getMockContext(ROUTES as never)} location={initialUrl} />
      </Wrapper>,
    );
  });
  await act(async () => {});
}

const text = () => document.body.textContent ?? '';
const pathname = () => getRouteInfoFromState(navigationRef.getRootState() as never).pathname;
const byLabel = (label: string) => document.querySelectorAll<HTMLElement>(`[aria-label="${label}"]`);

async function click(label: string) {
  const [el] = Array.from(byLabel(label));
  if (!el) throw new Error(`nothing labelled ${label}`);
  await act(async () => el.click());
  await act(async () => {});
}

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

describe('web build, phone width', () => {
  it('runs as the web platform', () => {
    expect(Platform.OS).toBe('web');
    expect(Object.keys(SHOWN).sort()).toEqual(MORE_TABS.map((t) => t.name).sort());
  });

  it('opens on Today, with four tabs plus More in the bar', async () => {
    await renderApp(`${BASE}/`);
    expect(text()).toContain('Nothing needs you right now');
    for (const tab of TABS) {
      expect([tab.title, byLabel(tab.title).length > 0]).toEqual([tab.title, tab.group === 'bar']);
    }
    expect(byLabel('More').length).toBeGreaterThan(0);
  });

  it('the browser\u2019s back from a More screen returns to More (#623)', async () => {
    await renderApp(`${BASE}/tasks`);
    await click('More');
    await click('Open People');
    expect(pathname()).toBe('/people');
    await act(async () => window.history.back());
    await act(async () => new Promise((done) => setTimeout(done, 50)));
    expect(pathname()).toBe('/more');
  });

  it('a More screen\u2019s Back returns to More (#623)', async () => {
    await renderApp(`${BASE}/tasks`);
    await click('More');
    await click('Open Drafts');
    await click('Back');
    expect(pathname()).toBe('/more');
  });

  it.each(MORE_TABS.map((t) => [t.title, t.name]))('opens %s from More', async (title, name) => {
    await renderApp(`${BASE}/more`);
    expect(pathname()).toBe('/more');
    await click(`Open ${title}`);
    expect(pathname()).toBe(`/${name}`);
    expect(text()).toContain(SHOWN[name]!);
    expect(text()).not.toContain('Chat with Friday');
  });

  it.each(MORE_TABS.map((t) => [t.name]))('loads /%s directly', async (name) => {
    await renderApp(`${BASE}/${name}`);
    expect(pathname()).toBe(`/${name}`);
    expect(text()).toContain(SHOWN[name]!);
    expect(text()).not.toMatch(/Unmatched Route/i);
  });
});

describe('browser tab title (#382)', () => {
  it('names the open screen with the owner’s assistant name', async () => {
    document.title = 'Assistant';
    await renderApp(`${BASE}/tasks`);
    expect(document.title).toBe('Tasks · Friday');
    await click('More');
    await click('Open People');
    expect(document.title).toBe('People · Friday');
  });

  it('Chat is the assistant itself', async () => {
    document.title = 'Assistant';
    await renderApp(`${BASE}/chat`);
    expect(document.title).toBe('Friday');
  });

  it('Today says so', async () => {
    document.title = 'Assistant';
    await renderApp(`${BASE}/`);
    expect(document.title).toBe('Today · Friday');
  });
});
