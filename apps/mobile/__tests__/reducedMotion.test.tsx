/** The native reduce-motion setting (#648 review): read once, cached, and
 * "reduced" until known, so nothing hides and snaps back. */
import { act, render, screen } from '@testing-library/react-native';
import { AccessibilityInfo, Text } from 'react-native';

import { primeReducedMotion, resetReducedMotionCache, useReducedMotion } from '@/useReducedMotion';

function Probe() {
  return <Text>{useReducedMotion() ? 'still' : 'moving'}</Text>;
}

afterEach(() => {
  resetReducedMotionCache();
  jest.restoreAllMocks();
});

it('says "reduced" until the OS has answered, then follows it', async () => {
  let answer: (v: boolean) => void = () => undefined;
  jest
    .spyOn(AccessibilityInfo, 'isReduceMotionEnabled')
    .mockReturnValue(new Promise<boolean>((resolve) => (answer = resolve)));
  await render(<Probe />);
  expect(screen.getByText('still')).toBeTruthy();
  await act(async () => answer(false));
  expect(screen.getByText('moving')).toBeTruthy();
});

it('a screen mounted after the start read knows the setting at once', async () => {
  const ask = jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(false);
  await primeReducedMotion();
  ask.mockClear();
  await render(<Probe />);
  expect(screen.getByText('moving')).toBeTruthy(); // first render, no hide-and-snap
  expect(ask).not.toHaveBeenCalled();
});

it('keeps the OS setting when it is on', async () => {
  jest.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(true);
  await primeReducedMotion();
  await render(<Probe />);
  expect(screen.getByText('still')).toBeTruthy();
});
