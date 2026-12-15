/**
 * Design tokens for Direction B, "Depth" (Phase 12, slice 1; the ADR for the
 * design system). Colour comes in a light and a dark set with the same keys;
 * type, spacing, radius, elevation and motion are shared.
 *
 * Every text or control colour is solid (no alpha), so its contrast with the
 * surfaces it sits on can be checked: `__tests__/themeContrast.test.ts` holds
 * every pair to WCAG 2.2 AA (4.5:1 text, 3:1 controls) in both sets. Glass is
 * for the tab bar and sheets only and stays at least 86 % opaque behind text.
 */

export interface Palette {
  dark: boolean;
  /** The page behind everything. */
  background: string;
  /** Cards, list rows, inputs: the solid level-1 surface. */
  surface: string;
  /** Raised cards and sheets: level 2. */
  surfaceRaised: string;
  text: string;
  /** Secondary text: timestamps, hints. Still 4.5:1 on every surface. */
  muted: string;
  /** Hairlines between rows and around cards (decoration, not a control edge). */
  border: string;
  /** The edge of a control that has no fill (secondary button, input, tab): 3:1. */
  controlBorder: string;
  /** The accent: primary buttons, links, the selected tab. */
  primary: string;
  onPrimary: string;
  /** A light wash of the accent behind a selected item. */
  primarySoft: string;
  /** The second accent (teal), for decoration and the aurora only. */
  accent2: string;
  danger: string;
  dangerSoft: string;
  warn: string;
  warnSoft: string;
  ok: string;
  okSoft: string;
  /** The diff and code panel (dark in both sets). */
  code: string;
  codeText: string;
  /** Lines a proposal adds, inside the code panel. */
  codeAdd: string;
  /** Glass for the tab bar and sheets (at most two layers on screen). */
  glass: string;
  glassRim: string;
  /** The dimmed layer behind a sheet. */
  scrim: string;
  /** Shadow colour for elevation (iOS and web; Android uses `elevation`). */
  shadow: string;
}

export const lightPalette: Palette = {
  dark: false,
  background: '#f4f6fb',
  surface: '#ffffff',
  surfaceRaised: '#eef0f8',
  text: '#10121c',
  muted: '#4f5469',
  border: '#e1e4ee',
  controlBorder: '#7a7f96',
  primary: '#4b57e8',
  onPrimary: '#ffffff',
  primarySoft: '#e8eafd',
  accent2: '#0f9e8f',
  danger: '#b42318',
  dangerSoft: '#fde8e6',
  warn: '#8a4b00',
  warnSoft: '#fff1d6',
  ok: '#0f7a52',
  okSoft: '#dcf5ea',
  code: '#141726',
  codeText: '#e7e9f5',
  codeAdd: '#5ee0a3',
  glass: 'rgba(255, 255, 255, 0.86)',
  glassRim: 'rgba(255, 255, 255, 0.9)',
  scrim: 'rgba(16, 18, 28, 0.36)',
  shadow: '#1f265a',
};

export const darkPalette: Palette = {
  dark: true,
  background: '#0b0d14',
  surface: '#161926',
  surfaceRaised: '#1b1f30',
  text: '#f1f3fb',
  muted: '#a9afc8',
  border: '#262a3a',
  controlBorder: '#6b7190',
  primary: '#8f9bff',
  onPrimary: '#0b0d14',
  primarySoft: '#262a4a',
  accent2: '#2dd4bf',
  danger: '#ffb4ab',
  dangerSoft: '#372f39',
  warn: '#fbbf5b',
  warnSoft: '#36302d',
  ok: '#6ee7b7',
  okSoft: '#22363a',
  code: '#070910',
  codeText: '#e7e9f5',
  codeAdd: '#5ee0a3',
  glass: 'rgba(24, 27, 42, 0.86)',
  glassRim: 'rgba(255, 255, 255, 0.1)',
  scrim: 'rgba(0, 0, 0, 0.55)',
  shadow: '#000000',
};

/** The 8 pt grid. `gutter` is the page edge. */
export const space = { xxs: 2, xs: 4, sm: 8, md: 12, lg: 16, gutter: 20, xl: 24, xxl: 32 } as const;

/** Corner radius: 22 on cards and sheets, 16 on controls, full on pills. */
export const radius = { sm: 10, control: 16, card: 22, pill: 999 } as const;

/** The smallest tappable size, in points (WCAG 2.5.5 and Apple's 44 pt). */
export const MIN_TARGET = 44;

/** The type scale: system fonts only (D8), tabular numbers where counts line up. */
export const type = {
  display: { fontSize: 34, lineHeight: 40, fontWeight: '800', letterSpacing: -0.6 },
  title: { fontSize: 22, lineHeight: 28, fontWeight: '700', letterSpacing: -0.2 },
  headline: { fontSize: 17, lineHeight: 22, fontWeight: '600' },
  body: { fontSize: 17, lineHeight: 24, fontWeight: '400' },
  callout: { fontSize: 15, lineHeight: 20, fontWeight: '400' },
  label: { fontSize: 15, lineHeight: 20, fontWeight: '600' },
  caption: { fontSize: 13, lineHeight: 18, fontWeight: '400' },
  /** The smallest size anywhere, tab labels included (D3: 11 pt or larger). */
  micro: { fontSize: 11, lineHeight: 14, fontWeight: '600' },
} as const;

export const tabularNumbers = { fontVariant: ['tabular-nums'] } as const;

/** Three elevation levels (0 is flat). Level 2 is raised cards and sheets. */
export function elevation(level: 0 | 1 | 2, p: Palette) {
  if (level === 0) return {};
  const strong = level === 2;
  return {
    shadowColor: p.shadow,
    shadowOpacity: p.dark ? (strong ? 0.45 : 0.3) : strong ? 0.14 : 0.08,
    shadowRadius: strong ? 24 : 8,
    shadowOffset: { width: 0, height: strong ? 10 : 2 },
    elevation: strong ? 8 : 2,
  };
}

/** Motion: spring-like, never longer than 350 ms (guardrail); none under
 * reduced motion (`useReducedMotion`), where changes are instant. */
export const motion = { fast: 150, base: 250, slow: 350, stagger: 30 } as const;

/** A duration, or 0 when the owner asked the system for reduced motion. */
export function duration(ms: number, reduced: boolean): number {
  return reduced ? 0 : Math.min(ms, motion.slow);
}
