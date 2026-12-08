/**
 * Tab icons drawn as inline SVG on the web instead of the Ionicons font
 * (#422): every icon has its outline, the outlines match the font, and no
 * screen pulls the font back into the web build.
 */
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative, sep } from 'node:path';

import { MORE, TABS } from '@/navigation';
import { EM, LINE, PATHS } from '@/tabIconPaths';

const ROOT = join(__dirname, '..');

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

describe('tab icons (#422)', () => {
  it('has an outline for every icon a tab names', () => {
    for (const tab of [...TABS, MORE]) expect(PATHS[tab.icon]).toMatch(/^M[\d. ]+.*Z$/);
  });

  it('draws in the font’s own box', () => {
    expect(EM).toBe(512);
    expect(LINE).toBeGreaterThan(EM);
  });

  it('the checked-in outlines are what the font holds', () => {
    const out = join(mkdtempSync(join(tmpdir(), 'tab-icons-')), 'tabIconPaths.ts');
    execFileSync(process.execPath, [join(ROOT, 'scripts', 'tab-icon-paths.mjs'), out], { stdio: 'pipe' });
    const fresh = readFileSync(out, 'utf8');
    const checkedIn = readFileSync(join(ROOT, 'src', 'tabIconPaths.ts'), 'utf8');
    if (fresh !== checkedIn) {
      throw new Error('src/tabIconPaths.ts is out of date: run node scripts/tab-icon-paths.mjs');
    }
  });

  it('only the native TabIcon imports the icon font', () => {
    const importers = [...sources(join(ROOT, 'app')), ...sources(join(ROOT, 'src'))].filter((path) =>
      /(from|import|require\()\s*['"]@expo\/vector-icons/.test(readFileSync(path, 'utf8')),
    );
    expect(importers.map((p) => relative(ROOT, p).split(sep).join('/'))).toEqual(['src/TabIcon.tsx']);
  });
});
