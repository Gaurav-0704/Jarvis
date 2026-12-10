/** Light and dark colour tokens, chosen from the OS setting. */
import { useColorScheme } from 'react-native';

export interface Theme {
  dark: boolean;
  background: string;
  surface: string;
  text: string;
  muted: string;
  border: string;
  primary: string;
  onPrimary: string;
  danger: string;
}

export const lightTheme: Theme = {
  dark: false,
  background: '#f7f7f9',
  surface: '#ffffff',
  text: '#16181d',
  muted: '#5b6170',
  border: '#d9dbe1',
  primary: '#2f5cd6',
  onPrimary: '#ffffff',
  danger: '#b3261e',
};

export const darkTheme: Theme = {
  dark: true,
  background: '#0f1115',
  surface: '#181b21',
  text: '#eef0f4',
  muted: '#a3a9b7',
  border: '#2c313b',
  primary: '#8aa8ff',
  onPrimary: '#0f1115',
  danger: '#ffb4ab',
};

/** The theme for the current OS colour scheme. */
export function useTheme(): Theme {
  return useColorScheme() === 'dark' ? darkTheme : lightTheme;
}

/** Width at which the tab bar moves to the side (tablet and desktop). */
export const WIDE_BREAKPOINT = 768;

/**
 * Background of the selected item in the wide-screen side rail: a light tint
 * of the primary colour over the rail's surface. It is solid, so its contrast
 * with the primary-coloured label can be checked (#557).
 */
export function railSelectedBackground(t: Theme, amount = 0.1): string {
  const channel = (hex: string, i: number) => parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16);
  return (
    '#' +
    [0, 1, 2]
      .map((i) => Math.round(channel(t.surface, i) * (1 - amount) + channel(t.primary, i) * amount))
      .map((v) => v.toString(16).padStart(2, '0'))
      .join('')
  );
}
