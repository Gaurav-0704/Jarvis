// Every text and control colour pair in the design tokens meets WCAG 2.2 AA
// in light and dark (Phase 12 slice 1, definition of done item 2): 4.5:1 for
// text, 3:1 for control edges and non-text indicators.
import { badgeColors } from '../src/components/Card';
import { darkTheme, lightTheme, railSelectedBackground } from '../src/theme';
import type { Theme } from '../src/theme';
import { type as typeScale } from '../src/themeTokens';

function rgb(color: string): [number, number, number, number] {
  const hex = color.match(/^#([0-9a-f]{6})$/i);
  if (hex) {
    const n = parseInt(hex[1]!, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 1];
  }
  const m = color.match(/^rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)$/);
  if (!m) throw new Error(`not a colour: ${color}`);
  return [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
}

/** `top` over `bottom` (alpha compositing), as a solid colour. */
function over(top: string, bottom: string): string {
  const [r, g, b, a] = rgb(top);
  const [r2, g2, b2] = rgb(bottom);
  const mixc = (x: number, y: number) => Math.round(x * a + y * (1 - a));
  return '#' + [mixc(r, r2), mixc(g, g2), mixc(b, b2)].map((v) => v.toString(16).padStart(2, '0')).join('');
}

function luminance(color: string): number {
  const [r, g, b] = rgb(color);
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrast(a: string, b: string): number {
  const [la, lb] = [luminance(a), luminance(b)];
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

const TEXT = 4.5;
const CONTROL = 3;

/** Every pair the components draw: [what, foreground, background, minimum]. */
function pairs(t: Theme): [string, string, string, number][] {
  // Glass is always over the page: check it at its least opaque.
  const glass = over(t.glass, t.background);
  const surfaces: [string, string][] = [
    ['background', t.background],
    ['surface', t.surface],
    ['surfaceRaised', t.surfaceRaised],
    ['glass', glass],
  ];
  const out: [string, string, string, number][] = [];
  for (const [name, bg] of surfaces) {
    for (const fg of ['text', 'muted', 'primary', 'danger', 'warn', 'ok'] as const) {
      out.push([`${fg} on ${name}`, t[fg], bg, TEXT]);
    }
    out.push([`controlBorder on ${name}`, t.controlBorder, bg, CONTROL]);
  }
  out.push(['onPrimary on primary', t.onPrimary, t.primary, TEXT]);
  out.push(['onPrimary on danger', t.onPrimary, t.danger, TEXT]);
  out.push(['primary on primarySoft (selected tab)', t.primary, t.primarySoft, TEXT]);
  out.push(['primary on rail selection', t.primary, railSelectedBackground(t), TEXT]);
  out.push(['codeText on code', t.codeText, t.code, TEXT]);
  out.push(['codeAdd on code', t.codeAdd, t.code, TEXT]);
  for (const [tone, c] of Object.entries(badgeColors(t))) {
    out.push([`badge ${tone}`, c.fg, c.bg, TEXT]);
  }
  return out;
}

describe.each([
  ['light', lightTheme],
  ['dark', darkTheme],
])('%s tokens', (_name, t) => {
  it.each(pairs(t))('%s meets its minimum contrast', (_what, fg, bg, min) => {
    expect(contrast(fg, bg)).toBeGreaterThanOrEqual(min);
  });

  it('keeps every text and control colour solid, so the pairs above are exact', () => {
    for (const key of ['text', 'muted', 'primary', 'onPrimary', 'danger', 'warn', 'ok', 'controlBorder'] as const) {
      expect(t[key]).toMatch(/^#[0-9a-f]{6}$/i);
    }
  });

  it('keeps glass at least 85 % opaque behind text', () => {
    expect(rgb(t.glass)[3]).toBeGreaterThanOrEqual(0.85);
  });

  it('has the same keys as the other set', () => {
    expect(Object.keys(t).sort()).toEqual(Object.keys(lightTheme).sort());
  });
});

it('never sets text smaller than 11 pt', () => {
  for (const style of Object.values(typeScale)) expect(style.fontSize).toBeGreaterThanOrEqual(11);
});
