/**
 * Detect a new deploy of the web app and reload (#76).
 *
 * The core serves the HTML shell with `Cache-Control: no-cache` and the
 * bundles under content-hashed names (`entry-<hash>.js`, cached for a year).
 * A fresh page load always gets the newest shell and bundle. But the iPhone
 * Home Screen app resumes from memory, so it keeps running the old bundle
 * until iOS discards it. When the app comes back to the foreground, this
 * fetches the shell (no-store) and compares its bundles (runtime, common and
 * entry, all content-hashed) with the ones running; if they differ, it
 * reloads.
 */
import { AppState, Platform } from 'react-native';

import { appBasePath } from '@/config';

const BUNDLE = /\/_expo\/static\/js\/web\/[\w-]+-[0-9a-f]{8,}\.js/g;
/** At most one check per this many ms. */
export const CHECK_EVERY_MS = 30_000;

/** The hashed bundle paths named in ``text``, sorted and joined, or null. */
export function bundlesOf(text: string): string | null {
  const found = [...new Set(text.match(BUNDLE) ?? [])].sort();
  return found.length ? found.join(' ') : null;
}

/** The bundles this page is running, from its script tags. */
export function runningBundles(doc: Document = document): string | null {
  return bundlesOf(Array.from(doc.scripts, (s) => s.src).join(' '));
}

/** Whether the deployed shell names different bundles. */
export async function newVersionDeployed(
  running: string | null,
  fetcher: typeof fetch = fetch,
): Promise<boolean> {
  const mine = running ? bundlesOf(running) : null;
  if (!mine) return false; // the dev server has no hashed bundles
  try {
    const r = await fetcher(`${appBasePath()}/`, { cache: 'no-store', credentials: 'omit' });
    if (!r.ok) return false;
    const deployed = bundlesOf(await r.text());
    return deployed !== null && deployed !== mine;
  } catch {
    return false; // offline: keep running
  }
}

/** A throttled check that calls ``reload`` once a new version is deployed. */
export function versionChecker(
  running: string | null,
  reload: () => void,
  fetcher: typeof fetch = fetch,
  now: () => number = Date.now,
): () => Promise<void> {
  let last = -Infinity;
  return async () => {
    if (now() - last < CHECK_EVERY_MS) return;
    last = now();
    if (await newVersionDeployed(running, fetcher)) reload();
  };
}

/** Start checking on return to the app (web only). Returns a stop function. */
export function watchForNewVersion(reload: () => void = () => window.location.reload()): () => void {
  if (Platform.OS !== 'web' || typeof document === 'undefined') return () => {};
  const check = versionChecker(runningBundles(), reload);
  const sub = AppState.addEventListener('change', (state) => {
    if (state === 'active') void check();
  });
  return () => sub?.remove();
}
