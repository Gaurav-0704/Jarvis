import { EM, LINE, PATHS } from '@/tabIconPaths';
import type { TabIconProps } from '@/TabIcon';

/**
 * A tab's icon on the web: the Ionicons outline as inline SVG, sized as the
 * font draws the glyph (a `size`-wide em box, one line tall), so the page
 * needs neither the 390 KB font nor its glyph map (#422). Decorative: the
 * tab or row carries the label.
 */
export function TabIcon({ name, color, size }: TabIconProps) {
  return (
    <svg
      width={size}
      height={(size * LINE) / EM}
      viewBox={`0 0 ${EM} ${LINE}`}
      fill={color}
      aria-hidden="true"
      focusable="false"
      style={{ display: 'block', flexShrink: 0 }}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
