import { Platform } from 'react-native';

import { appBasePath } from '@/config';

/**
 * Register the service worker on every web load (#145), not only when push
 * is turned on, so the app shell is cached and opens while the laptop is
 * asleep. The worker caches the shell and hashed static files only: never
 * API responses, data or tokens (public/sw.js, ADR 0031).
 */
export async function registerShell(
  nav: Navigator | undefined = typeof navigator === 'undefined' ? undefined : navigator,
): Promise<boolean> {
  if (Platform.OS !== 'web' || !nav || !('serviceWorker' in nav)) return false;
  const base = appBasePath();
  try {
    await nav.serviceWorker.register(`${base}/sw.js`, { scope: `${base}/` });
    return true;
  } catch {
    return false; // http (not localhost) or blocked: the app still works online
  }
}
