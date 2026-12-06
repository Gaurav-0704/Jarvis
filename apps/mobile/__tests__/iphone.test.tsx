/** Phase 9 slice 1 (#270): iPhone first, the Home Screen web app. */
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';

import { fireEvent, render, screen, act } from '@testing-library/react-native';

import type { ApiClient } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import { IOS_SAFARI_LINK_HINT, LinkThisDevice, linkCodeFromInput } from '@/auth/LinkThisDevice';
import type { TokenStore } from '@/auth/tokenStore';
import { phoneKind } from '@/offline/device';
import { offlineMessage, TAILSCALE_HINT } from '@/offline/OfflineBanner';
import type { Env } from '@/push/webPush';

const IPHONE =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1';
const ANDROID =
  'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36';
const DESKTOP =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36';

function env(userAgent: string, standalone = false, maxTouchPoints = 5): Env {
  return {
    userAgent,
    standalone,
    hasServiceWorker: true,
    hasPushManager: true,
    hasNotification: true,
    maxTouchPoints,
  };
}

describe('which phone browser this is', () => {
  it('tells the Home Screen app from Safari on an iPhone', () => {
    expect(phoneKind(env(IPHONE, true), 'web')).toBe('ios-home-screen');
    expect(phoneKind(env(IPHONE, false), 'web')).toBe('ios-safari');
    expect(phoneKind(env(ANDROID), 'web')).toBe('android');
    expect(phoneKind(env(DESKTOP, false, 0), 'web')).toBe('other');
  });

  it('native builds go by the platform, not the (missing) user agent', () => {
    expect(phoneKind(env(undefined as unknown as string), 'ios')).toBe('ios-home-screen');
    expect(phoneKind(env(undefined as unknown as string), 'android')).toBe('android');
  });
});

describe('Tailscale off on a phone', () => {
  const now = new Date(2026, 11, 6, 9, 0);
  it('says first that Tailscale may be off, on a phone only', () => {
    const phone = offlineMessage('Friday', null, now, true);
    expect(phone.startsWith(TAILSCALE_HINT)).toBe(true);
    expect(phone).toContain('Friday');
    expect(offlineMessage('Friday', null, now, false)).not.toContain('Tailscale');
  });
});

describe('linking inside the Home Screen app', () => {
  it('takes the code from a pasted link, or the code itself', () => {
    expect(linkCodeFromInput('https://laptop.tail1234.ts.net/app/#link=ABCD-EFGH-JKMN')).toBe(
      'ABCD-EFGH-JKMN',
    );
    expect(linkCodeFromInput('  abcd-efgh-jkmn ')).toBe('abcd-efgh-jkmn');
    // A link with no valid code gives nothing, never the URL itself.
    expect(linkCodeFromInput('https://laptop.tail1234.ts.net/app/#link=<script>')).toBe('');
    expect(linkCodeFromInput('https://evil.example/#other=1')).toBe('');
    // Typed text that isn't shaped like a code is never sent.
    expect(linkCodeFromInput('https://laptop.tail1234.ts.net/app/?link=ABCD')).toBe('');
    expect(linkCodeFromInput('x'.repeat(41))).toBe('');
  });

  const store: TokenStore = { load: async () => null, save: async () => {}, clear: async () => {} };
  async function mount(phone: 'ios-safari' | 'ios-home-screen') {
    const api = {
      linkOptions: jest.fn(async () => ({ challenge_id: 'c1', options: { challenge: 'AQ' } })),
      linkVerify: jest.fn(async () => ({ link_id: 'l1', match: '482913' })),
      linkClaim: jest.fn(async () => ({ status: 'waiting' })),
      me: jest.fn(),
      setToken: jest.fn(),
      newKey: jest.fn(async () => undefined),
      forgetKey: jest.fn(async () => undefined),
    };
    const passkeys = { create: jest.fn(async () => ({ id: 'new' })), get: jest.fn() };
    await render(
      <AuthProvider
        store={store}
        passkeys={passkeys as never}
        makeClient={() => api as unknown as ApiClient}
      >
        <LinkThisDevice phone={phone} />
      </AuthProvider>,
    );
    return api;
  }

  it('in Safari on an iPhone, says the Home Screen app keeps its own sign-in', async () => {
    await mount('ios-safari');
    expect(await screen.findByText(IOS_SAFARI_LINK_HINT)).toBeTruthy();
  });

  it('in the Home Screen app, links with a pasted link (no hint)', async () => {
    const api = await mount('ios-home-screen');
    expect(screen.queryByText(IOS_SAFARI_LINK_HINT)).toBeNull();
    await act(async () => {
      fireEvent.changeText(
        screen.getByLabelText('Link code or link'),
        'https://laptop.tail1234.ts.net/app/#link=ABCD-EFGH-JKMN',
      );
      fireEvent.changeText(screen.getByLabelText('Name for this device'), 'iPhone');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Link this device' }));
    });
    expect(api.linkOptions).toHaveBeenCalledWith('ABCD-EFGH-JKMN', 'iPhone');
  });
});

describe('the Home Screen app shell', () => {
  const pub = join(__dirname, '..', 'public');
  const html = readFileSync(join(pub, 'index.html'), 'utf8');

  it('uses the whole screen and pads to the safe areas', () => {
    expect(html).toMatch(/name="viewport"[^>]*viewport-fit=cover/);
    expect(html).toContain('env(safe-area-inset-top)');
    expect(html).toContain('env(safe-area-inset-bottom)');
  });

  it("doesn't zoom into fields on a touch screen (16px)", () => {
    expect(html).toMatch(/@media \(pointer: coarse\)[\s\S]*font-size: 16px/);
  });

  it('points at icons that exist, with a maskable one', () => {
    expect(html).toContain('href="/app/apple-touch-icon.png"');
    expect(existsSync(join(pub, 'apple-touch-icon.png'))).toBe(true);
    const manifest = JSON.parse(readFileSync(join(pub, 'manifest.webmanifest'), 'utf8')) as {
      icons: { src: string; purpose: string }[];
      display: string;
    };
    expect(manifest.display).toBe('standalone');
    for (const icon of manifest.icons) {
      expect(existsSync(join(pub, icon.src.replace('/app/', '')))).toBe(true);
    }
    expect(manifest.icons.some((i) => i.purpose === 'maskable')).toBe(true);
  });
});
