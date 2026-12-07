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
 * reloads, once the service worker holds the new build (#407 review).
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

/** How long to wait for the service worker to store a new build. */
export const PREPARE_TIMEOUT_MS = 60_000;

/** The parts of a service worker container this needs (a test seam). */
export interface WorkerContainer {
  controller: { postMessage(message: unknown, transfer: Transferable[]): void } | null;
}

/**
 * Reload into a new deploy once it can open (#407 review). With a service
 * worker, ask it to store the new build whole first: on a slow network the
 * reload is served the worker's cached shell, and reloading before it holds
 * the new build would open the old one again, and reload again on every
 * return to the app, losing what was typed. No worker: reload at once. The
 * core unreachable, or no answer: no reload until the next check.
 */
export function reloadWhenReady(
  reload: () => void,
  workers: WorkerContainer | undefined = typeof navigator === 'undefined' ? undefined : navigator.serviceWorker,
  timeoutMs: number = PREPARE_TIMEOUT_MS,
): Promise<boolean> {
  const worker = workers?.controller;
  if (!worker || typeof MessageChannel === 'undefined') {
    reload();
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const done = (ready: boolean) => {
      clearTimeout(timer);
      channel.port1.close();
      if (ready) reload();
      resolve(ready);
    };
    // No answer in time: leave the page as it is; the next return checks again.
    const timer = setTimeout(() => done(false), timeoutMs);
    // `cannot-store`: the core answered but the worker can't keep this build
    // (storage full, a missing file). Reload anyway: online, the page gets
    // the new build from the network. `unreachable`: try on the next return.
    channel.port1.onmessage = (event: MessageEvent) =>
      done(Boolean(event.data?.ready) || event.data?.reason === 'cannot-store');
    worker.postMessage({ type: 'prepare-update' }, [channel.port2]);
  });
}

/** Start checking on return to the app (web only). Returns a stop function. */
export function watchForNewVersion(
  reload: () => void = () => void reloadWhenReady(() => window.location.reload()),
): () => void {
  if (Platform.OS !== 'web' || typeof document === 'undefined') return () => {};
  const check = versionChecker(runningBundles(), reload);
  const sub = AppState.addEventListener('change', (state) => {
    if (state === 'active') void check();
  });
  return () => sub?.remove();
}
