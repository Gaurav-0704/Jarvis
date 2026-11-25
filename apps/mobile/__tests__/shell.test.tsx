import { act, screen } from '@testing-library/react-native';
import { renderRouter } from 'expo-router/testing-library';
import * as fs from 'node:fs';
import * as path from 'node:path';

import type { ApiClient, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { TABS } from '@/navigation';

import ActivityScreen from '../app/(tabs)/activity';
import ApprovalsScreen from '../app/(tabs)/approvals';
import CalendarScreen from '../app/(tabs)/calendar';
import CommitmentsScreen from '../app/(tabs)/commitments';
import DecisionsScreen from '../app/(tabs)/decisions';
import ChatScreen from '../app/(tabs)/index';
import TabsLayout from '../app/(tabs)/_layout';
import PeopleScreen from '../app/(tabs)/people';
import SettingsScreen from '../app/(tabs)/settings';
import TasksScreen from '../app/(tabs)/tasks';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

function signedInProvider() {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const api = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    chatMessages: jest.fn(async () => ({ items: [], next_cursor: null })),
  } as unknown as ApiClient;
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <AuthProvider store={store} makeClient={() => api}>
        {children}
      </AuthProvider>
    );
  };
}

async function renderShell() {
  await renderRouter(
    {
      '(tabs)/_layout': TabsLayout,
      '(tabs)/index': ChatScreen,
      '(tabs)/tasks': TasksScreen,
      '(tabs)/commitments': CommitmentsScreen,
      '(tabs)/people': PeopleScreen,
      '(tabs)/approvals': ApprovalsScreen,
      '(tabs)/decisions': DecisionsScreen,
      '(tabs)/activity': ActivityScreen,
      '(tabs)/calendar': CalendarScreen,
      '(tabs)/settings': SettingsScreen,
    },
    { initialUrl: '/', wrapper: signedInProvider() },
  );
  await act(async () => {});
}

describe('tab shell', () => {
  it('defines the tabs from the brief, plus Commitments and People, in order', () => {
    expect(TABS.map((t) => t.title)).toEqual([
      'Chat',
      'Tasks',
      'Commitments',
      'People',
      'Approvals',
      'Decision Log',
      'Activity',
      'Calendar',
      'Settings',
    ]);
  });

  it('shows every tab and uses the assistant name from the server', async () => {
    await renderShell();
    for (const tab of TABS) {
      expect(screen.getAllByLabelText(tab.title).length).toBeGreaterThan(0);
    }
    expect(screen.getByText('Chat with Friday')).toBeTruthy();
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
