/**
 * Motion (Phase 12 slice 6) and the reduced-motion audit: every animation
 * is transform or opacity, at most 350 ms, and still under reduced motion.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import fs from 'fs';
import path from 'path';
import { Animated, StyleSheet, Text } from 'react-native';

import { Orb } from '@/chat/Orb';
import { scrimAnimation, Sheet } from '@/components/Sheet';
import { MAX_STAGGER, RISE, RiseIn, riseDelay } from '@/motion/RiseIn';
import { TabPill } from '@/motion/TabPill';
import { motion } from '@/themeTokens';

import { pillIndex } from '../app/(tabs)/_layout';

let mockReduced = false;
jest.mock('@/useReducedMotion', () => ({ useReducedMotion: () => mockReduced }));

// The animations themselves run on the native driver; these tests check what
// each one starts from, where it goes and how long it takes.
let timing: jest.SpyInstance;
let loop: jest.SpyInstance;
beforeEach(() => {
  mockReduced = false;
  timing = jest.spyOn(Animated, 'timing');
  loop = jest.spyOn(Animated, 'loop');
});
afterEach(() => jest.restoreAllMocks());

const flat = (id: string) => StyleSheet.flatten(screen.getByTestId(id, { includeHiddenElements: true }).props.style);
const translate = (id: string, key: 'translateX' | 'translateY') =>
  (flat(id).transform as Record<string, number>[]).find((x) => key in x)?.[key];
const configs = () => timing.mock.calls.map((c) => c[1] as Animated.TimingAnimationConfig);

describe('cards rise in', () => {
  it('stagger 30 ms apart, capped so a long list never trickles in', () => {
    expect(riseDelay(0)).toBe(0);
    expect(riseDelay(1)).toBe(motion.stagger);
    expect(riseDelay(100)).toBe(MAX_STAGGER * motion.stagger);
    expect(riseDelay(MAX_STAGGER) + motion.base).toBeLessThanOrEqual(500);
  });

  it('start hidden and low, then rise into place in 250 ms', async () => {
    await render(
      <RiseIn index={2}>
        <Text>Card</Text>
      </RiseIn>,
    );
    expect(flat('rise-in').opacity).toBe(0);
    expect(translate('rise-in', 'translateY')).toBe(RISE);
    expect(configs()).toEqual([
      expect.objectContaining({
        toValue: 1,
        duration: motion.base,
        delay: riseDelay(2),
        useNativeDriver: true,
      }),
    ]);
  });

  it('are simply there under reduced motion', async () => {
    mockReduced = true;
    await render(
      <RiseIn index={5}>
        <Text>Card</Text>
      </RiseIn>,
    );
    expect(flat('rise-in').opacity).toBe(1);
    expect(translate('rise-in', 'translateY')).toBe(0);
    expect(timing).not.toHaveBeenCalled();
  });
});

describe('the tab pill', () => {
  it('sits on the open bar tab, or on the tab a screen was opened from', () => {
    expect(pillIndex('index')).toBe(0);
    expect(pillIndex('chat')).toBe(1);
    expect(pillIndex('more')).toBe(4);
    expect(pillIndex('people')).toBe(4); // opened from More
    expect(pillIndex('commitments')).toBe(3); // a Tasks segment
    expect(pillIndex('nowhere')).toBeNull();
  });

  const layout = async () => {
    await act(async () => {
      fireEvent(screen.getByTestId('tab-pill-track', { includeHiddenElements: true }), 'layout', {
        nativeEvent: { layout: { width: 500, height: 60 } },
      });
    });
  };

  it('slides to the next tab in 250 ms', async () => {
    const view = await render(<TabPill index={0} count={5} />);
    await layout();
    timing.mockClear();
    await view.rerender(<TabPill index={2} count={5} />);
    expect(configs()).toEqual([
      expect.objectContaining({ toValue: 200, duration: motion.base, useNativeDriver: true }),
    ]);
  });

  it('jumps under reduced motion', async () => {
    mockReduced = true;
    const view = await render(<TabPill index={0} count={5} />);
    await layout();
    await view.rerender(<TabPill index={3} count={5} />);
    expect(translate('tab-pill', 'translateX')).toBe(300);
    expect(timing).not.toHaveBeenCalled();
  });

  it('hides when no bar tab is open', async () => {
    await render(<TabPill index={null} count={5} />);
    await layout();
    expect(screen.queryByTestId('tab-pill', { includeHiddenElements: true })).toBeNull();
  });
});

describe('the sheet', () => {
  it('fades its scrim and slides its panel up in 350 ms', async () => {
    await render(
      <Sheet visible title="Sources" onClose={() => undefined}>
        <Text>Body</Text>
      </Sheet>,
    );
    expect(scrimAnimation(false)).toBe('fade');
    expect(translate('sheet-panel', 'translateY')).toBeGreaterThan(0);
    expect(configs()).toEqual([
      expect.objectContaining({ toValue: 1, duration: motion.slow, useNativeDriver: true }),
    ]);
  });

  it('is simply there under reduced motion', async () => {
    mockReduced = true;
    await render(
      <Sheet visible title="Sources" onClose={() => undefined}>
        <Text>Body</Text>
      </Sheet>,
    );
    expect(scrimAnimation(true)).toBe('none');
    expect(translate('sheet-panel', 'translateY')).toBe(0);
    expect(timing).not.toHaveBeenCalled();
  });
});

describe('the orb', () => {
  it('breathes while a task works', async () => {
    await render(<Orb working />);
    expect(loop).toHaveBeenCalled();
  });

  it('stays still under reduced motion', async () => {
    mockReduced = true;
    await render(<Orb working />);
    expect(loop).not.toHaveBeenCalled();
    expect(flat('orb-working').opacity).toBe(1);
  });
});

describe('reduced-motion audit', () => {
  // Every file that animates must also honour reduced motion and stay within
  // the guardrails: transform and opacity only, durations from the tokens.
  const roots = ['app', 'src'].map((d) => path.join(__dirname, '..', d));
  const files = roots.flatMap(function walk(dir: string): string[] {
    return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e: fs.Dirent) => {
      const p = path.join(dir, e.name);
      return e.isDirectory() ? walk(p) : /\.tsx?$/.test(e.name) ? [p] : [];
    });
  });
  const animating = files.filter((f) =>
    /Animated\.(timing|spring|decay|loop)|animationType=/.test(fs.readFileSync(f, 'utf8')),
  );

  it('finds the animations', () => {
    expect(animating.map((f) => path.basename(f)).sort()).toEqual([
      'Orb.tsx',
      'RiseIn.tsx',
      'Sheet.tsx',
      'TabPill.tsx',
    ]);
  });

  it.each(animating.map((f) => [path.basename(f), f]))(
    '%s honours reduced motion and the tokens',
    (_n, file) => {
      const src = fs.readFileSync(file as string, 'utf8');
      expect(src).toMatch(/useReducedMotion\(\)/);
      expect(src).not.toMatch(/duration:\s*\d/); // durations come from `motion`
      expect(src).not.toMatch(/Animated\.spring/); // timing only: capped and predictable
      expect(src).not.toMatch(/animationType=\{?['"]slide/); // the panel slides itself
    },
  );
});
