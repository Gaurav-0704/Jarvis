/** Today (Phase 12 D2): what needs the owner, from existing reads only. */
import { act, fireEvent, render, screen } from '@testing-library/react-native';

import type { ApiClient, CalendarEvent, Commitment, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { guardianState, loadToday, localDay, needsYou } from '@/today/today';
import { TodayScreen } from '@/today/TodayScreen';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }) }));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const NOW = new Date(2026, 11, 15, 9, 0); // 15 Dec 2026, 09:00 local
const page = <T,>(items: T[]) => ({ items, next_cursor: null });

const commitment = (id: string, extra: Partial<Commitment>): Commitment => ({
  id,
  who: 'Sam',
  what: 'send the deck',
  due: null,
  direction: 'by_me',
  status: 'open',
  source_ref: 'msg:1',
  source: null,
  possible_duplicate_of: null,
  person_id: null,
  task_id: null,
  created_at: '2026-12-01T00:00:00Z',
  completed_at: null,
  ...extra,
});
const event = (id: string, start: string, extra: Partial<CalendarEvent> = {}): CalendarEvent => ({
  id,
  title: `Event ${id}`,
  starts_at: start,
  ends_at: new Date(new Date(start).getTime() + 3600_000).toISOString(),
  location: null,
  status: 'confirmed',
  source_ref: null,
  ...extra,
});

function api(over: Partial<Record<keyof ApiClient, jest.Mock>> = {}) {
  return {
    badges: jest.fn(async () => ({ approvals_waiting: 2 })),
    commitments: jest.fn(async ({ status }: { status: string }) =>
      status === 'open'
        ? page([
            commitment('later', { due: '2026-12-20' }),
            commitment('today', { due: '2026-12-15' }),
            commitment('late', { due: '2026-12-10', direction: 'to_me' }),
            commitment('undated', {}),
          ])
        : page([
            commitment('s1', { status: 'suggested', task_id: 't1' }),
            commitment('s2', { status: 'suggested', task_id: 't1' }),
          ]),
    ),
    calendarEvents: jest.fn(async () => [
      event('b', new Date(2026, 11, 15, 14).toISOString()),
      event('a', new Date(2026, 11, 15, 10).toISOString(), { location: 'Room 4' }),
      event('x', new Date(2026, 11, 15, 11).toISOString(), { status: 'cancelled' }),
    ]),
    securityReport: jest.fn(async () => ({ open_findings: 0, kill_switch: false, audit_log_ok: true })),
    ...over,
  } as unknown as ApiClient;
}

describe('loadToday', () => {
  it('counts approvals with /badges (never the list, which marks them seen)', async () => {
    const a = api({ approvals: jest.fn() });
    const d = await loadToday(a, NOW);
    expect(d.approvals).toBe(2);
    expect((a as unknown as { approvals: jest.Mock }).approvals).not.toHaveBeenCalled();
  });

  it('keeps promises due today or earlier, soonest first; events today, not cancelled, by start', async () => {
    const d = await loadToday(api(), NOW);
    expect(d.due!.map((c) => c.id)).toEqual(['late', 'today']);
    expect(d.events!.map((e) => e.id)).toEqual(['a', 'b']);
    expect(d.suggested).toEqual({ count: 2, tasks: ['t1'] });
    expect(needsYou(d)).toBe(2 + 2 + 2);
  });

  it('asks the calendar for the local day', async () => {
    const a = api();
    await loadToday(a, NOW);
    const [start, end] = (a.calendarEvents as unknown as jest.Mock).mock.calls[0];
    expect(start).toEqual(new Date(2026, 11, 15));
    expect(end.getTime() - start.getTime()).toBe(24 * 3600_000);
    expect(localDay(NOW)).toBe('2026-12-15');
  });

  it('a part that fails leaves the rest', async () => {
    const d = await loadToday(
      api({
        badges: jest.fn(() => {
          throw new Error('at once');
        }),
        securityReport: jest.fn(async () => Promise.reject(new Error('offline'))),
      }),
      NOW,
    );
    expect(d.approvals).toBeNull();
    expect(d.guardian).toBeNull();
    expect(d.due).toHaveLength(2);
  });

  it('says the Guardian\u2019s state in words', () => {
    expect(guardianState({ open_findings: 0, kill_switch: false, audit_log_ok: true })).toEqual({
      level: 'calm',
      text: 'All clear',
    });
    expect(guardianState({ open_findings: 3, kill_switch: false, audit_log_ok: true }).text).toBe(
      '3 findings to review',
    );
    expect(guardianState({ open_findings: 0, kill_switch: true, audit_log_ok: true }).level).toBe('alert');
    expect(guardianState({ open_findings: 0, kill_switch: false, audit_log_ok: false }).text).toMatch(
      /activity log/,
    );
  });
});

async function mount(client: ApiClient) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const full = Object.assign(client, {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    dailyTask: jest.fn(async () => null),
  });
  await render(
    <AuthProvider store={store} makeClient={() => full}>
      <TodayScreen />
    </AuthProvider>,
  );
  await act(async () => {});
}

describe('Today screen', () => {
  beforeEach(() => mockPush.mockClear());

  it('leads with how many things need the owner, and each row opens where it is handled', async () => {
    jest.useFakeTimers({ now: NOW, doNotFake: ['nextTick', 'setImmediate', 'queueMicrotask'] });
    try {
      await mount(api());
      expect(screen.getByRole('header', { name: '6 things need you' })).toBeTruthy();
      expect(screen.getByText('You promised Sam: send the deck')).toBeTruthy();
      expect(screen.getByText('Sam promised you: send the deck')).toBeTruthy();
      expect(screen.getByText('Overdue')).toBeTruthy();
      expect(screen.getByText('Event a')).toBeTruthy();
      expect(screen.queryByText('Event x')).toBeNull();
      expect(screen.getByText('All clear')).toBeTruthy();
      await act(async () => {
        fireEvent.press(screen.getByRole('button', { name: /^Approvals waiting/ }));
      });
      expect(mockPush).toHaveBeenLastCalledWith(expect.stringMatching(/\/approvals$/));
      await act(async () => {
        fireEvent.press(screen.getByRole('button', { name: /^Suggestions to review/ }));
      });
      expect(mockPush).toHaveBeenLastCalledWith({
        pathname: '/task/[id]',
        params: { id: 't1', focus: 'suggestions' },
      });
      await act(async () => {
        fireEvent.press(screen.getByRole('button', { name: /^All clear/ }));
      });
      expect(mockPush).toHaveBeenLastCalledWith(expect.stringMatching(/\/settings$/));
    } finally {
      jest.useRealTimers();
    }
  });

  it('says plainly when nothing needs the owner, and when a part couldn\u2019t load', async () => {
    await mount(
      api({
        badges: jest.fn(async () => ({ approvals_waiting: 0 })),
        commitments: jest.fn(async () => page([])),
        calendarEvents: jest.fn(async () => Promise.reject(new Error('offline'))),
      }),
    );
    expect(screen.getByRole('header', { name: 'Nothing needs you right now' })).toBeTruthy();
    expect(screen.getByText('No promises due today')).toBeTruthy();
    expect(screen.getByText('Couldn\u2019t load the calendar')).toBeTruthy();
  });
});
