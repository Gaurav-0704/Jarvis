/** #375: Google labels follow what was granted, not always "read-only". */
import { render, screen, waitFor } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import type { ApiClient, GoogleStatus, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { accessLabel, accessSentence } from '@/google/grants';
import { GoogleSettings } from '@/google/GoogleSettings';

import CalendarScreen, { emptyCalendarBody } from '../app/(tabs)/calendar';
import GoogleCallbackScreen, { forgetCallbackParams } from '../app/google-callback';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), canGoBack: () => true }),
}));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };
const STATUS: GoogleStatus = {
  configured: true,
  connected: true,
  status: 'active',
  account: 'owner@example.com',
  last_sync_at: null,
  last_sync_outcome: null,
  emails: 12,
  open_items: 3,
  receipts: [],
  drafts_enabled: true,
  calendar_enabled: true,
};

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(), ...api };
  await render(
    <AuthProvider
      store={store}
      makeClient={() => client as unknown as ApiClient}
      passkeys={{ create: jest.fn(), get: jest.fn() }}
    >
      {ui}
    </AuthProvider>,
  );
}

describe('access labels', () => {
  it('say exactly what was granted', () => {
    expect(accessLabel({})).toBe('read-only');
    expect(accessLabel({ drafts_enabled: true })).toBe('read, plus drafts');
    expect(accessLabel({ calendar_enabled: true })).toBe('read, plus its own calendar');
    expect(accessLabel({ drafts_enabled: true, calendar_enabled: true })).toBe(
      'read, plus drafts and its own calendar',
    );
    expect(accessSentence({})).toBe('Read-only');
  });

  it('the callback names the grant', async () => {
    forgetCallbackParams();
    Object.assign(window, {
      location: { search: '?code=4%2Fabc&state=st8', pathname: '/app/google-callback' },
      history: { replaceState: jest.fn() },
    });
    await mount(<GoogleCallbackScreen />, {
      googleCallback: jest.fn(async () => ({ connected: true, account: 'owner@example.com', reconnected: true })),
      googleStatus: jest.fn(async () => STATUS),
    });
    expect(
      await screen.findByText('Connected owner@example.com (read, plus drafts and its own calendar).'),
    ).toBeTruthy();
    expect(screen.queryByText(/read-only/)).toBeNull();
  });

  it('Settings names the grant', async () => {
    await mount(<GoogleSettings open={jest.fn()} />, { googleStatus: jest.fn(async () => STATUS) });
    await waitFor(() =>
      expect(screen.getByText(/^Read, plus drafts and its own calendar\. 12 emails synced/)).toBeTruthy(),
    );
    expect(screen.queryByText(/^Read-only\./)).toBeNull();
  });
});

describe('Calendar empty state', () => {
  it('follows calendar access', async () => {
    expect(emptyCalendarBody(true)).toMatch(/^Events you approve appear here/);
    expect(emptyCalendarBody(false)).toMatch(/Settings > Google/);
    expect(emptyCalendarBody(null)).toBeUndefined();
    await mount(<CalendarScreen />, {
      calendarEvents: jest.fn(async () => []),
      googleStatus: jest.fn(async () => STATUS),
    });
    expect(await screen.findByText(/^Events you approve appear here/)).toBeTruthy();
    expect(screen.queryByText(/once calendar access is connected/)).toBeNull();
  });
});
