/**
 * Which kind of phone browser is this (#270, iPhone first)?
 *
 * The iPhone Home Screen app (a web app added to the Home Screen) keeps its
 * own storage, separate from Safari: signing in or linking in Safari doesn't
 * sign in the Home Screen app. These helpers let screens say so.
 */
import { Platform } from 'react-native';

import { currentEnv, isIos, type Env } from '@/push/webPush';

export type PhoneKind = 'ios-home-screen' | 'ios-safari' | 'android' | 'other';

/** The phone kind for a browser environment (null: not a browser). */
export function phoneKind(env: Env | null): PhoneKind {
  if (!env) return Platform.OS === 'ios' ? 'ios-home-screen' : Platform.OS === 'android' ? 'android' : 'other';
  if (isIos(env.userAgent, env.maxTouchPoints)) return env.standalone ? 'ios-home-screen' : 'ios-safari';
  if (/Android/.test(env.userAgent)) return 'android';
  return 'other';
}

/** This device's phone kind, read from the running browser or platform. */
export function currentPhoneKind(): PhoneKind {
  return phoneKind(currentEnv());
}

/** True on a phone, where the server is reached over Tailscale. */
export function onPhone(kind: PhoneKind = currentPhoneKind()): boolean {
  return kind !== 'other';
}
