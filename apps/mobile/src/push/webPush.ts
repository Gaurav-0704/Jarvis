/**
 * Browser Web Push (issue #32). Web only; native push is Phase 9.
 *
 * iPhone/iPad: Safari supports web push only for a web app added to the
 * Home Screen (iOS 16.4+), so we detect that case and explain it instead of
 * offering a button that can't work.
 */
import { fromBase64Url } from '@/api/base64url';
import { appBasePath } from '@/config';

export type PushSupport = 'supported' | 'ios-needs-home-screen' | 'unsupported';

export interface Env {
  userAgent: string;
  standalone: boolean;
  hasServiceWorker: boolean;
  hasPushManager: boolean;
  hasNotification: boolean;
  /** Touch points; iPadOS reports a Mac user agent but has touch. */
  maxTouchPoints?: number;
}

export function currentEnv(): Env | null {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') return null;
  const standalone =
    (typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches) ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true;
  return {
    userAgent: navigator.userAgent,
    standalone,
    hasServiceWorker: 'serviceWorker' in navigator,
    hasPushManager: 'PushManager' in window,
    hasNotification: 'Notification' in window,
    maxTouchPoints: navigator.maxTouchPoints ?? 0,
  };
}

export function isIos(userAgent: string, maxTouchPoints = 0): boolean {
  if (/iPhone|iPad|iPod/.test(userAgent)) return true;
  // iPadOS 13+ reports a Mac user agent; a touch-capable 'Mac' is an iPad.
  return /Macintosh/.test(userAgent) && maxTouchPoints > 1;
}

/** Can this browser receive web push right now? */
export function pushSupport(env: Env | null): PushSupport {
  if (!env) return 'unsupported';
  if (isIos(env.userAgent, env.maxTouchPoints) && !env.standalone) return 'ios-needs-home-screen';
  return env.hasServiceWorker && env.hasPushManager && env.hasNotification ? 'supported' : 'unsupported';
}

export interface BrowserSubscription {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}

/** Register the worker, ask permission, and subscribe with the VAPID key. */
export async function subscribe(vapidPublicKey: string): Promise<BrowserSubscription> {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') throw new Error('Notifications are blocked for this site.');
  const base = appBasePath();
  const registration = await navigator.serviceWorker.register(`${base}/sw.js`, { scope: `${base}/` });
  await navigator.serviceWorker.ready;
  const existing = await registration.pushManager.getSubscription();
  const sub =
    existing ??
    (await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: fromBase64Url(vapidPublicKey),
    }));
  const json = sub.toJSON() as { endpoint?: string; keys?: { p256dh?: string; auth?: string } };
  if (!json.endpoint || !json.keys?.p256dh || !json.keys.auth) {
    throw new Error('The browser returned an incomplete subscription.');
  }
  return { endpoint: json.endpoint, keys: { p256dh: json.keys.p256dh, auth: json.keys.auth } };
}

/** Remove this browser's push subscription, if any. */
export async function unsubscribe(): Promise<void> {
  const registration = await navigator.serviceWorker.getRegistration(`${appBasePath()}/`);
  const sub = await registration?.pushManager.getSubscription();
  await sub?.unsubscribe();
}
