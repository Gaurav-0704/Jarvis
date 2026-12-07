/** #377: the email page's header follows the theme, and approvals show
 * event times formatted in the event's (the owner's) zone, not raw ISO. */
import { render } from '@testing-library/react-native';

import type { Approval } from '@/api/client';
import { payloadLines } from '@/approvals/ApprovalCard';
import { formatRangeIn } from '@/format';

import EmailScreen from '../app/email/[id]';

const mockScreen = jest.fn((_props: { options: Record<string, unknown> }) => null);
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useLocalSearchParams: () => ({ id: 'e1' }),
  Stack: { Screen: (props: { options: Record<string, unknown> }) => mockScreen(props) },
}));
jest.mock('@/auth/AuthContext', () => ({
  useAuth: () => ({ call: () => new Promise(() => undefined) }),
}));
jest.mock('@/theme', () => {
  const actual = jest.requireActual('@/theme');
  return { ...actual, useTheme: () => actual.darkTheme };
});

describe('email header (#377)', () => {
  it('uses the dark theme colours', async () => {
    const { darkTheme } = jest.requireActual('@/theme');
    await render(<EmailScreen />);
    const options = mockScreen.mock.calls.at(-1)?.[0].options;
    expect(options).toMatchObject({
      headerStyle: { backgroundColor: darkTheme.surface },
      headerTintColor: darkTheme.text,
    });
  });
});

describe('event times (#377)', () => {
  it('formats a start and end in the given zone', () => {
    const text = formatRangeIn('2026-12-15T15:00:00+00:00', '2026-12-15T15:45:00+00:00', 'America/New_York');
    expect(text).toMatch(/Dec 15, 2026/);
    expect(text).toMatch(/10:00\sAM to 10:45\sAM$/);
  });

  it('shows the full end when it is another day', () => {
    const text = formatRangeIn('2026-12-15T23:30:00+00:00', '2026-12-16T00:30:00+00:00', 'UTC');
    expect(text).toMatch(/Dec 15, 2026.*to Dec 16, 2026/);
  });

  it('an unknown zone falls back; a value that is not a date stays as it is', () => {
    expect(formatRangeIn('2026-12-15T15:00:00Z', '2026-12-15T15:45:00Z', 'Mars/Olympus')).toMatch(/2026/);
    expect(formatRangeIn('s', 'e', 'UTC')).toBe('s to e');
  });

  it('an approval shows no raw ISO time', () => {
    const lines = payloadLines({
      id: 'a1',
      action: 'calendar.event.create',
      status: 'pending',
      payload: {
        title: 'Meeting (power.example)',
        start: '2026-12-15T10:00:00-05:00',
        end: '2026-12-15T10:45:00-05:00',
        time_zone: 'America/New_York',
      },
    } as unknown as Approval);
    expect(lines[1]).toMatch(/^Dec 15, 2026, 10:00\sAM to 10:45\sAM \(America\/New_York\)$/);
    expect(lines.join(' ')).not.toMatch(/T\d\d:\d\d/);
  });
});
