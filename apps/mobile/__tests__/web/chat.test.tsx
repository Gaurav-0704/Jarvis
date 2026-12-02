/**
 * The chat on the web build (the iPhone Home Screen app): newest message at
 * the bottom, text upright (#81). react-native-web 0.21 flipped the inverted
 * list three times, so the thread showed upside down with the newest message
 * on top. Rendered with react-dom into jsdom, like the exported app.
 */
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import type { Root } from 'react-dom/client';
import { Platform } from 'react-native';

import type { ApiClient, Me, Message, Page } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { Thread } from '@/chat/Thread';

jest.mock('expo-router', () => ({ useRouter: () => ({ push: jest.fn() }) }));
jest.mock('@expo/vector-icons/Ionicons', () => () => null);

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= NoResize;

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const msg = (id: string, role: Message['role'], body: string, at: string): Message => ({
  id,
  task_id: null,
  role,
  body,
  created_at: at,
});
// The API returns newest first.
const NEWEST_FIRST: Message[] = [
  msg('m3', 'assistant', 'Newest: reply three', '2026-11-26T20:45:33Z'),
  msg('m2', 'user', 'Middle: message two', '2026-11-26T20:45:20Z'),
  msg('m1', 'user', 'Oldest: message one', '2026-11-26T20:45:10Z'),
];

let root: Root | null = null;
let host: HTMLElement | null = null;

afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  root = null;
});

async function renderThread(page: Page<Message>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const api = { me: async () => ME, setToken: () => {}, newKey: async () => undefined, forgetKey: async () => undefined } as unknown as ApiClient;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <AuthProvider store={store} makeClient={() => api}>
        <Thread threadKey="main" load={async () => page} send={jest.fn()} emptyTitle="Empty" />
      </AuthProvider>,
    );
  });
  await act(async () => {});
}

/** Elements whose own text is ``text`` (the deepest match). */
function find(text: string): HTMLElement {
  const all = Array.from(document.querySelectorAll<HTMLElement>('div, span'));
  const hit = all.filter((e) => e.textContent === text);
  const deepest = hit.find((e) => !hit.some((o) => o !== e && e.contains(o)));
  if (!deepest) throw new Error(`no element with text ${text}`);
  return deepest;
}

/** How many vertical flips (scaleY(-1)) sit between ``el`` and the page. */
function flips(el: HTMLElement): number {
  let n = 0;
  for (let e: HTMLElement | null = el; e; e = e.parentElement) {
    const tf = `${e.style.transform} ${getComputedStyle(e).transform}`;
    if (/scaleY\(-1\)|matrix\(1, 0, 0, -1/.test(tf)) n += 1;
  }
  return n;
}

describe('chat on the web build', () => {
  it('runs as the web platform', () => {
    expect(Platform.OS).toBe('web');
  });

  it('shows the newest message at the bottom, oldest at the top', async () => {
    await renderThread({ items: NEWEST_FIRST, next_cursor: null });
    const oldest = find('Oldest: message one');
    const middle = find('Middle: message two');
    const newest = find('Newest: reply three');
    const follows = (a: Node, b: Node) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(follows(oldest, middle)).toBe(true);
    expect(follows(middle, newest)).toBe(true);
  });

  it('renders text upright (no net flip)', async () => {
    await renderThread({ items: NEWEST_FIRST, next_cursor: null });
    for (const text of ['Oldest: message one', 'Newest: reply three']) {
      expect([text, flips(find(text)) % 2]).toEqual([text, 0]);
    }
  });

  it('offers earlier messages at the top when there are more', async () => {
    await renderThread({ items: NEWEST_FIRST, next_cursor: 'older' });
    const more = document.querySelector('[aria-label="Load earlier messages"]');
    expect(more).not.toBeNull();
    expect(
      Boolean(more!.compareDocumentPosition(find('Oldest: message one')) & Node.DOCUMENT_POSITION_FOLLOWING),
    ).toBe(true);
  });
});
