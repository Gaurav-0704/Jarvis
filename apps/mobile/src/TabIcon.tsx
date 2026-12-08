import Ionicons from '@expo/vector-icons/Ionicons';

import type { IconName } from '@/tabIconPaths';

export interface TabIconProps {
  name: IconName;
  color: string;
  size: number;
}

/**
 * A tab's icon. Native draws it from the Ionicons font, which ships inside
 * the app; the web draws the same outline as inline SVG (TabIcon.web.tsx),
 * so the page never downloads the font (#422).
 */
export function TabIcon({ name, color, size }: TabIconProps) {
  return <Ionicons name={name} color={color} size={size} />;
}
