import { Text, type TextProps } from 'react-native';

import { useTheme } from '@/theme';

/** Text in the theme's text colour (light or dark); a style's own colour
 * still wins. For screens drawn before the themed app shell, such as sign-in
 * (#270: the page behind them follows the system theme). */
export function ThemedText({ style, ...props }: TextProps) {
  const t = useTheme();
  return <Text {...props} style={[{ color: t.text }, style]} />;
}
