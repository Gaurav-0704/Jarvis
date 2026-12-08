/**
 * The web TabIcon (#422): the Ionicons outline as inline SVG, sized like the
 * font's glyph, in the given colour, hidden from screen readers.
 */
import { act } from 'react';
import { createRoot } from 'react-dom/client';

import { TabIcon } from '@/TabIcon';
import { EM, LINE, PATHS } from '@/tabIconPaths';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it('draws the icon as an inline SVG, not with the font', () => {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(<TabIcon name="calendar-outline" color="#123456" size={24} />));
  const svg = host.querySelector('svg')!;
  expect(svg).not.toBeNull();
  expect(svg.getAttribute('width')).toBe('24');
  expect(Number(svg.getAttribute('height'))).toBeCloseTo((24 * LINE) / EM);
  expect(svg.getAttribute('viewBox')).toBe(`0 0 ${EM} ${LINE}`);
  expect(svg.getAttribute('fill')).toBe('#123456');
  expect(svg.getAttribute('aria-hidden')).toBe('true');
  expect(svg.querySelector('path')!.getAttribute('d')).toBe(PATHS['calendar-outline']);
  expect(host.textContent).toBe(''); // no font glyph character
  act(() => root.unmount());
  host.remove();
});
