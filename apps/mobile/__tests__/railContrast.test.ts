// The selected item in the wide-screen side rail must keep its label readable
// (#557): the label is the primary colour, so its background must contrast
// with it at WCAG AA (4.5:1) in both themes.
import { darkTheme, lightTheme, railSelectedBackground } from '../src/theme';

function luminance(hex: string): number {
  const linear = (i: number) => {
    const c = parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(0) + 0.7152 * linear(1) + 0.0722 * linear(2);
}

function contrast(a: string, b: string): number {
  const [la, lb] = [luminance(a), luminance(b)];
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

describe('side rail selected item (#557)', () => {
  it.each([
    ['light', lightTheme],
    ['dark', darkTheme],
  ])('keeps the %s label at AA contrast', (_name, t) => {
    const bg = railSelectedBackground(t);
    expect(bg).toMatch(/^#[0-9a-f]{6}$/);
    expect(bg).not.toBe(t.surface);
    expect(contrast(t.primary, bg)).toBeGreaterThanOrEqual(4.5);
  });
});
