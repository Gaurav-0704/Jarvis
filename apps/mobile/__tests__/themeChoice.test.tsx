// Light / Dark / System (Phase 12 D6), the base components' 44 pt targets,
// and the reduced-motion hook.
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { readdirSync, readFileSync } from 'fs';
import { join } from 'path';
import { StyleSheet, Text } from 'react-native';
import * as RN from 'react-native';

import { AppearanceSetting } from '@/AppearanceSetting';
import { Button } from '@/components/Button';
import { Card } from '@/components/Card';
import { ListRow } from '@/components/ListRow';
import { SegmentTabs } from '@/components/SegmentTabs';
import { Sheet } from '@/components/Sheet';
import { darkTheme, lightTheme, themeFor, ThemeProvider, useTheme } from '@/theme';
import type { Appearance, AppearanceStore } from '@/theme';
import { duration, MIN_TARGET, motion } from '@/themeTokens';

function memoryStore(initial: Appearance | null = null) {
  let saved = initial;
  const store: AppearanceStore & { saved: () => Appearance | null } = {
    load: jest.fn(async () => saved),
    save: jest.fn(async (v: Appearance) => {
      saved = v;
    }),
    saved: () => saved,
  };
  return store;
}

function Probe() {
  const t = useTheme();
  return <Text testID="probe">{t.dark ? 'dark' : 'light'}</Text>;
}

describe('appearance', () => {
  it('follows the OS under System and overrides it otherwise', () => {
    expect(themeFor('system', 'dark')).toBe(darkTheme);
    expect(themeFor('system', 'light')).toBe(lightTheme);
    expect(themeFor('system', null)).toBe(lightTheme);
    expect(themeFor('light', 'dark')).toBe(lightTheme);
    expect(themeFor('dark', 'light')).toBe(darkTheme);
  });

  it('defaults to System, and switching saves the choice on the device', async () => {
    jest.spyOn(RN, 'useColorScheme').mockReturnValue('light');
    const store = memoryStore();
    await render(
      <ThemeProvider store={store}>
        <AppearanceSetting />
        <Probe />
      </ThemeProvider>,
    );
    await act(async () => undefined);
    expect(screen.getByRole('tab', { name: 'System' })).toBeSelected();
    expect(screen.getByTestId('probe')).toHaveTextContent('light');

    await fireEvent.press(screen.getByRole('tab', { name: 'Dark' }));
    expect(screen.getByTestId('probe')).toHaveTextContent('dark');
    expect(screen.getByRole('tab', { name: 'Dark' })).toBeSelected();
    expect(store.saved()).toBe('dark');
  });

  it('starts with the choice saved on this device', async () => {
    jest.spyOn(RN, 'useColorScheme').mockReturnValue('dark');
    await render(
      <ThemeProvider store={memoryStore('light')}>
        <Probe />
      </ThemeProvider>,
    );
    await act(async () => undefined);
    expect(screen.getByTestId('probe')).toHaveTextContent('light');
  });

  it('paints the saved choice on the first frame when the store can read at once (web)', async () => {
    jest.spyOn(RN, 'useColorScheme').mockReturnValue('light');
    const store = { ...memoryStore('dark'), peek: () => 'dark' as const };
    const seen: string[] = [];
    function Spy() {
      seen.push(useTheme().dark ? 'dark' : 'light');
      return null;
    }
    await render(
      <ThemeProvider store={store}>
        <Spy />
      </ThemeProvider>,
    );
    expect(seen[0]).toBe('dark');
    expect(seen).not.toContain('light');
  });

  it('keeps a choice made before a slow saved read answers', async () => {
    jest.spyOn(RN, 'useColorScheme').mockReturnValue('light');
    let answer: (v: Appearance | null) => void = () => undefined;
    const slow: AppearanceStore = {
      load: jest.fn(() => new Promise<Appearance | null>((r) => (answer = r))),
      save: jest.fn(async () => undefined),
    };
    await render(
      <ThemeProvider store={slow}>
        <AppearanceSetting />
        <Probe />
      </ThemeProvider>,
    );
    await fireEvent.press(screen.getByRole('tab', { name: 'Dark' }));
    await act(async () => answer('light'));
    expect(screen.getByTestId('probe')).toHaveTextContent('dark');
  });

  it('ignores a saved value it does not know, and a store that fails', async () => {
    jest.spyOn(RN, 'useColorScheme').mockReturnValue('dark');
    const broken: AppearanceStore = {
      load: jest.fn(async () => {
        throw new Error('blocked');
      }),
      save: jest.fn(async () => {
        throw new Error('blocked');
      }),
    };
    await render(
      <ThemeProvider store={broken}>
        <AppearanceSetting />
        <Probe />
      </ThemeProvider>,
    );
    await act(async () => undefined);
    expect(screen.getByTestId('probe')).toHaveTextContent('dark');
    await fireEvent.press(screen.getByRole('tab', { name: 'Light' }));
    await act(async () => undefined);
    expect(screen.getByTestId('probe')).toHaveTextContent('light');
  });

  afterEach(() => jest.restoreAllMocks());
});

/** The flattened style of a pressable (its style may be a function of state). */
function styleOf(el: { props: { style?: unknown } }) {
  const s = el.props.style;
  return StyleSheet.flatten(typeof s === 'function' ? s({ pressed: false }) : s) as Record<string, unknown>;
}

describe('44 pt targets', () => {
  it.each(['primary', 'secondary', 'danger', 'ghost'] as const)('a %s button', async (tone) => {
    await render(<Button label="Go" tone={tone} onPress={jest.fn()} />);
    const s = styleOf(screen.getByRole('button', { name: 'Go' }));
    expect(s.minHeight).toBeGreaterThanOrEqual(MIN_TARGET);
    expect(s.minWidth).toBeGreaterThanOrEqual(MIN_TARGET);
  });

  it('a segment tab', async () => {
    await render(<SegmentTabs label="Show" options={[{ label: 'A', value: 'a' }]} value="a" onChange={jest.fn()} />);
    const s = styleOf(screen.getByRole('tab', { name: 'A' }));
    expect(s.minHeight).toBeGreaterThanOrEqual(MIN_TARGET);
    expect(s.minWidth).toBeGreaterThanOrEqual(MIN_TARGET);
  });

  it('a pressable card and list row', async () => {
    await render(
      <>
        <Card onPress={jest.fn()} accessibilityLabel="Card">
          <Text>x</Text>
        </Card>
        <ListRow title="Devices" subtitle="2 active" onPress={jest.fn()} />
      </>,
    );
    expect(styleOf(screen.getByRole('button', { name: 'Card' })).minHeight).toBeGreaterThanOrEqual(MIN_TARGET);
    expect(styleOf(screen.getByRole('button', { name: 'Devices, 2 active' })).minHeight).toBeGreaterThanOrEqual(
      MIN_TARGET,
    );
  });

  it('a sheet closes from its labelled Close button', async () => {
    const onClose = jest.fn();
    await render(
      <Sheet visible title="Sources" onClose={onClose}>
        <Text>one</Text>
      </Sheet>,
    );
    const close = screen.getAllByRole('button', { name: 'Close' }).find((b) => styleOf(b).minHeight)!;
    expect(styleOf(close).minHeight).toBeGreaterThanOrEqual(MIN_TARGET);
    await fireEvent.press(close);
    expect(onClose).toHaveBeenCalled();
  });
});

describe('motion', () => {
  it('is capped at 350 ms and is zero under reduced motion', () => {
    expect(duration(motion.base, false)).toBe(250);
    expect(duration(1000, false)).toBe(350);
    expect(duration(motion.slow, true)).toBe(0);
  });
});

it('the base components take every colour from the tokens', () => {
  const dir = join(__dirname, '..', 'src', 'components');
  for (const f of readdirSync(dir)) {
    const src = readFileSync(join(dir, f), 'utf8');
    expect({ file: f, colours: src.match(/['"]#[0-9a-f]{3,8}['"]|rgba?\(/gi) ?? [] }).toEqual({ file: f, colours: [] });
  }
});
