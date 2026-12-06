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

function asJson(sub: PushSubscription): BrowserSubscription {
  const json = sub.toJSON() as { endpoint?: string; keys?: { p256dh?: string; auth?: string } };
  if (!json.endpoint || !json.keys?.p256dh || !json.keys.auth) {
    throw new Error('The browser returned an incomplete subscription.');
  }
  return { endpoint: json.endpoint, keys: { p256dh: json.keys.p256dh, auth: json.keys.auth } };
}

/** Whether a subscription was made with this server key. A subscription made
 * with an old VAPID key is refused by the push service, so it is replaced. */
export function sameKey(sub: PushSubscription, vapidPublicKey: string): boolean {
  const have = sub.options?.applicationServerKey;
  if (!have) return true; // the browser doesn't say: keep it
  const a = new Uint8Array(have);
  const b = fromBase64Url(vapidPublicKey);
  return a.length === b.length && a.every((v, i) => v === b[i]);
}

/** The current subscription with this key, made if missing (no prompt once
 * permission is granted). `fresh` replaces whatever the browser holds: after
 * the push service dropped it (the server has none) the browser can still
 * return the same dead endpoint, and re-sending it would fail again. */
async function ensure(
  registration: ServiceWorkerRegistration,
  vapidPublicKey: string,
  fresh = false,
): Promise<PushSubscription> {
  const existing = await registration.pushManager.getSubscription();
  if (existing && !fresh && sameKey(existing, vapidPublicKey)) return existing;
  await existing?.unsubscribe();
  return registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: fromBase64Url(vapidPublicKey),
  });
}

/** Register the worker, ask permission, and subscribe with the VAPID key,
 * for this owner. Always a fresh subscription: the owner turned it on. */
export async function subscribe(vapidPublicKey: string, owner: string): Promise<BrowserSubscription> {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') throw new Error('Notifications are blocked for this site.');
  const base = appBasePath();
  const registration = await navigator.serviceWorker.register(`${base}/sw.js`, { scope: `${base}/` });
  await navigator.serviceWorker.ready;
  const sub = asJson(await ensure(registration, vapidPublicKey, true));
  setWanted(owner);
  return sub;
}

/** SHA-256 of the endpoint, hex: what the server returns as
 * `endpoint_sha256`, so the endpoint itself is never sent back. */
export async function endpointHash(endpoint: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

/**
 * Keep this device's subscription current (renewal). Browsers can replace a
 * subscription (the worker re-subscribes on `pushsubscriptionchange`), the
 * push service can drop it, and the server can rotate its key. Called when
 * the app opens or comes back; it never asks for permission and does
 * nothing on a device where this owner didn't turn notifications on.
 *
 * Returns the subscription to send to the server, or null when the server
 * already holds the right one.
 */
export async function renewal(
  vapidPublicKey: string,
  serverHash: string | null | undefined,
  owner: string,
): Promise<BrowserSubscription | null> {
  if (!wanted(owner) || typeof Notification === 'undefined' || Notification.permission !== 'granted') return null;
  const registration = await navigator.serviceWorker.getRegistration(`${appBasePath()}/`);
  if (!registration) return null;
  // The server holds none (dropped as gone, or never sent): start fresh.
  const sub = asJson(await ensure(registration, vapidPublicKey, !serverHash));
  return (await endpointHash(sub.endpoint)) === serverHash ? null : sub;
}

// Who turned notifications on for this browser: the owner's id, or OFF when
// it was turned off here (a flag only, no subscription data). Renewal runs
// only for that owner, so it never turns notifications back on by itself or
// for someone else signing in on the same browser (rule 10).
export const WANTED_KEY = 'push.wanted';
export const OFF = '0';

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

/** The stored flag: an owner id, OFF, or null when never set. */
export function wantedFlag(): string | null {
  try {
    return storage()?.getItem(WANTED_KEY) ?? null;
  } catch {
    return null;
  }
}

export function wanted(owner: string): boolean {
  return owner !== OFF && wantedFlag() === owner;
}

/** Turned on for `owner`, or off (null) on this browser. */
export function setWanted(owner: string | null): void {
  try {
    storage()?.setItem(WANTED_KEY, owner ?? OFF);
  } catch {
    // Private browsing may refuse storage: renewal then waits for the owner.
  }
}

/** Remove this browser's push subscription, if any. */
export async function unsubscribe(): Promise<void> {
  setWanted(null);
  const registration = await navigator.serviceWorker.getRegistration(`${appBasePath()}/`);
  const sub = await registration?.pushManager.getSubscription();
  await sub?.unsubscribe();
}
