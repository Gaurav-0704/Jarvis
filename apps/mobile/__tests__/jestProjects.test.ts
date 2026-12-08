/**
 * The two jest projects split the tests on every OS (#436): the web project
 * finds the web tests, and the native one runs none of them. On Windows a
 * `<rootDir>` pattern held backslashes and the web project found nothing.
 */
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';

const ROOT = join(__dirname, '..');
const WEB_TEST = /__tests__[\\/]web[\\/]/;

function listed(project: 'native' | 'web'): string[] {
  const out = execFileSync(
    process.execPath,
    [require.resolve('jest/bin/jest'), '--listTests', '--json', '--selectProjects', project],
    { cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
  );
  return JSON.parse(out) as string[];
}

describe('jest projects (#436)', () => {
  it('the web project finds the web tests, and only those', () => {
    const web = listed('web');
    expect(web.length).toBeGreaterThan(0);
    expect(web.filter((path) => !WEB_TEST.test(path))).toEqual([]);
  });

  it('the native project runs no web test', () => {
    const native = listed('native');
    expect(native.length).toBeGreaterThan(0);
    expect(native.filter((path) => WEB_TEST.test(path))).toEqual([]);
  });
});
