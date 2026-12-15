/**
 * Every in-app path survives the web base path (#363). Expo Router strips
 * the base path ("/app") from a pushed path with no word boundary, so a bare
 * "/approvals" became "rovals" (Unmatched Route). Paths go through
 * `appHref`, which adds the base path first.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

import { getUrlWithReactNavigationConcessions } from 'expo-router/build/fork/getStateFromPath-forks';

import { appHref, tabHref } from '@/navigation';
import { routeFor } from '@/sources';

const BASE = '/app';
const APP = join(__dirname, '..', 'app');
const SRC = join(__dirname, '..', 'src');

/** What Expo Router routes to after stripping the base path. */
function landsOn(pushed: string): string {
  return getUrlWithReactNavigationConcessions(pushed, BASE).nonstandardPathname;
}

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

/** Every screen's pathname, from the files in app/ ("(tabs)/approvals.tsx" -> "/approvals"). */
function screenPaths(): string[] {
  return files(APP)
    .map((f) => relative(APP, f).replace(/\\/g, '/'))
    .filter((f) => f.endsWith('.tsx') && !f.split('/').pop()!.startsWith('_'))
    .map((f) =>
      `/${f.replace(/\.tsx$/, '')}`
        .replace(/\/\([^)]+\)/g, '')
        .replace(/\/index$/, '/')
        .replace(/\[(\w+)\]/g, 'x1'),
    );
}

beforeAll(() => {
  process.env.EXPO_BASE_URL = BASE;
});

describe('every screen is reachable under the base path', () => {
  const paths = screenPaths();

  it('finds the screens, including one that starts like the base path', () => {
    expect(paths).toEqual(expect.arrayContaining(['/approvals', '/settings', '/task/x1', '/email/x1']));
  });

  it.each(screenPaths())('%s', (path) => {
    const expected = `${path.replace(/^\/+|\/+$/g, '')}/`.replace(/^\/$/, '/');
    expect(landsOn(appHref(path, true))).toBe(expected === '/' ? '/' : expected);
  });

  it('a bare path that starts with the base letters is what broke', () => {
    expect(landsOn('/approvals')).toBe('rovals/'); // the bug: never push this
  });

  it('tab links and source links use the base path', () => {
    expect(landsOn(tabHref('approvals', true))).toBe('approvals/');
    expect(landsOn(routeFor('/approvals', true)!.pathname)).toBe('approvals/');
    expect(landsOn(routeFor('/calendar#event-1', true)!.pathname)).toBe('calendar/');
  });
});

describe('no screen pushes a bare path that starts with the base letters', () => {
  it.each([...files(APP), ...files(SRC)].filter((f) => /\.tsx?$/.test(f)))('%s', (file) => {
    const text = readFileSync(file, 'utf8');
    // A literal in-app path beginning "/app…" must go through appHref/tabHref.
    expect(text).not.toMatch(/(?:push|replace|navigate)\(\s*['"`]\/app/);
    expect(text).not.toMatch(/pathname:\s*['"`]\/app/);
    expect(text).not.toMatch(/href=\{?\s*['"`]\/app/);
  });
});
