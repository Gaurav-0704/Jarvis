import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { ApiError } from '@/api/client';
import type { ApiClient, Me, PushConfig } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { IOS_HELP, PushSettings } from '@/push/PushSettings';
import { pushSupport } from '@/push/webPush';
import type { Env } from '@/push/webPush';

const DESKTOP: Env = {
  userAgent: 'Mozilla/5.0 (Windows NT 10.0) Chrome/140',
  standalone: false,
  hasServiceWorker: true,
  hasPushManager: true,
  hasNotification: true,
};
const IPHONE = { ...DESKTOP, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari' };

describe('pushSupport', () => {
  it('needs Add to Home Screen on iPhone Safari', () => {
    expect(pushSupport(IPHONE)).toBe('ios-needs-home-screen');
    expect(pushSupport({ ...IPHONE, standalone: true })).toBe('supported');
  });
  it('treats a touch-capable Mac user agent as iPad', () => {
    const ipad = { ...DESKTOP, userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari', maxTouchPoints: 5 };
    expect(pushSupport(ipad)).toBe('ios-needs-home-screen');
    expect(pushSupport({ ...ipad, maxTouchPoints: 0 })).toBe('supported');
  });

  it('detects missing APIs and non-browser runtimes', () => {
    expect(pushSupport(DESKTOP)).toBe('supported');
    expect(pushSupport({ ...DESKTOP, hasPushManager: false })).toBe('unsupported');
    expect(pushSupport(null)).toBe('unsupported');
  });
});

const ME: Me = { user_id: 'u', display_name: 'O', assistant_name: 'Friday', device_id: 'd' };
const SUB = { endpoint: 'https://fcm.googleapis.com/fcm/send/x', keys: { p256dh: 'p', auth: 'a' } };

async function mount(env: Env | null, api: Record<string, jest.Mock>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined), ...api } as unknown as ApiClient;
  const browser = { subscribe: jest.fn(async () => SUB), unsubscribe: jest.fn(async () => undefined) };
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      <PushSettings env={env} browser={browser} />
    </AuthProvider>,
  );
  return browser;
}

const config = (c: PushConfig) => jest.fn(async () => c);

describe('PushSettings', () => {
  it('explains Add to Home Screen on iPhone instead of offering a button', async () => {
    await mount(IPHONE, { pushConfig: config({ public_key: 'K', subscribed: false }) });
    await waitFor(() => expect(screen.getByText(IOS_HELP)).toBeTruthy());
    expect(screen.queryByRole('button', { name: 'Turn on notifications' })).toBeNull();
  });

  it('says when the server has no VAPID key', async () => {
    await mount(DESKTOP, { pushConfig: config({ public_key: null, subscribed: false }) });
    await waitFor(() => expect(screen.getByText(/not set up on the server/)).toBeTruthy());
  });

  it('subscribes this device with the server key, then sends a test', async () => {
    const putPushSubscription = jest.fn(async () => undefined);
    const pushTest = jest.fn(async () => ({ sent: 1, failed: 0, removed: 0 }));
    const browser = await mount(DESKTOP, {
      pushConfig: config({ public_key: 'VAPIDKEY', subscribed: false }),
      putPushSubscription,
      pushTest,
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Turn on notifications' })).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Turn on notifications' }));
    });
    expect(browser.subscribe).toHaveBeenCalledWith('VAPIDKEY', 'u'); // for this owner
    expect(putPushSubscription).toHaveBeenCalledWith(SUB);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Send test notification' }));
    });
    expect(screen.getByText('Test notification sent.')).toBeTruthy();
  });

  it('turns off on this device', async () => {
    const deletePushSubscription = jest.fn(async () => undefined);
    const browser = await mount(DESKTOP, {
      pushConfig: config({ public_key: 'K', subscribed: true }),
      deletePushSubscription,
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Turn off on this device' })).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Turn off on this device' }));
    });
    expect(browser.unsubscribe).toHaveBeenCalled();
    expect(deletePushSubscription).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Turn on notifications' })).toBeTruthy();
  });

  it('shows a readable error when the server rejects the subscription', async () => {
    await mount(DESKTOP, {
      pushConfig: config({ public_key: 'K', subscribed: false }),
      putPushSubscription: jest.fn(async () => Promise.reject(new ApiError(503, 'push_not_configured'))),
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Turn on notifications' })).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Turn on notifications' }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/not set up on the server/);
  });
});
