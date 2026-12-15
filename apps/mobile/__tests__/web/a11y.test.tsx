/**
 * Accessibility on the web build (#376), checked in the DOM that
 * react-native-web renders, which is what screen readers read:
 * - the filter tabs are a named tab list with the current tab selected;
 * - Approve and Reject name the request they act on.
 */
import { act } from 'react';
import type { ReactElement } from 'react';
import { createRoot } from 'react-dom/client';
import type { Root } from 'react-dom/client';

import type { ApiClient, Approval, Me } from '@/api/client';
import { ApprovalCard } from '@/approvals/ApprovalCard';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';

import CommitmentsScreen from '../../app/(tabs)/commitments';
import TasksScreen from '../../app/(tabs)/tasks';

jest.mock('expo-router', () => ({ useRouter: () => ({ push: jest.fn() }), useLocalSearchParams: () => ({}) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const EMPTY = { items: [], next_cursor: null };

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= NoResize;

let root: Root | null = null;
let host: HTMLElement | null = null;

afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  root = null;
});

async function show(ui: ReactElement) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const api = {
    me: async () => ME,
    setToken: () => {},
    newKey: async () => undefined,
    forgetKey: async () => undefined,
    tasks: async () => EMPTY,
    commitments: async () => EMPTY,
  } as unknown as ApiClient;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <AuthProvider store={store} makeClient={() => api}>
        {ui}
      </AuthProvider>,
    );
  });
  await act(async () => {});
}

function tabs(listName: string) {
  const list = document.querySelector(`[role="tablist"][aria-label="${listName}"]`);
  if (!list) throw new Error(`no tab list named ${listName}`);
  return Array.from(list.querySelectorAll<HTMLElement>('[role="tab"]')).map((t) => ({
    el: t,
    name: t.getAttribute('aria-label'),
    selected: t.getAttribute('aria-selected'),
  }));
}

describe('filter tabs on the web build (#376)', () => {
  it.each([
    ['commitments', <CommitmentsScreen key="c" />, 'Show commitments', ['Suggested', 'Open', 'Done']],
    ['tasks', <TasksScreen key="t" />, 'Show tasks', null],
  ] as const)('%s: a named tab list, one tab selected, selection follows a press', async (_, ui, listName, names) => {
    await show(ui);
    const before = tabs(listName);
    if (names) expect(before.map((t) => t.name)).toEqual(names);
    expect(before.every((t) => t.name)).toBe(true); // every tab has a name
    expect(before.filter((t) => t.selected === 'true')).toHaveLength(1);
    const other = before.find((t) => t.selected !== 'true')!;
    await act(async () => other.el.click());
    await act(async () => {});
    const after = tabs(listName);
    expect(after.find((t) => t.name === other.name)?.selected).toBe('true');
    expect(after.filter((t) => t.selected === 'true')).toHaveLength(1);
  });

  it('Space selects a tab, as Enter does', async () => {
    await show(<CommitmentsScreen />);
    const other = tabs('Show commitments').find((t) => t.selected !== 'true')!;
    const space = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
    await act(async () => other.el.dispatchEvent(space));
    await act(async () => {});
    expect(space.defaultPrevented).toBe(true); // the page doesn't scroll
    expect(tabs('Show commitments').find((t) => t.name === other.name)?.selected).toBe('true');
  });
});

describe('approval buttons on the web build (#376)', () => {
  const approval: Approval = {
    id: 'a1',
    task_id: null,
    action: 'email.draft',
    target: 'to:alex@example.com',
    summary: 'Draft reply to Alex about Friday',
    risk: 'medium',
    status: 'pending',
    created_at: '2026-11-22T10:00:00Z',
    expires_at: null,
    decided_at: null,
  };

  it('name the request they act on', async () => {
    await show(<ApprovalCard approval={approval} />);
    const names = Array.from(document.querySelectorAll('[role="button"]')).map((b) => b.getAttribute('aria-label'));
    expect(names).toContain('Approve: Draft reply to Alex about Friday');
    expect(names).toContain('Reject: Draft reply to Alex about Friday');
    expect(names).not.toContain('Approve');
  });
});
