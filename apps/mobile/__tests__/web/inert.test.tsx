/**
 * Screens hidden while a saved session is checked are `inert` on web, so Tab
 * can't reach their inputs (#384, #404 review). react-native-web passes no
 * `inert` prop through, so the hook sets the attribute on the DOM node.
 */
import { act, useRef } from 'react';
import type { ComponentRef } from 'react';
import { createRoot } from 'react-dom/client';
import { TextInput, View } from 'react-native';

import { useInertWhile } from '@/useInertWhile';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Screens({ hidden }: { hidden: boolean }) {
  const ref = useRef<ComponentRef<typeof View>>(null);
  useInertWhile(ref, hidden);
  return (
    <View ref={ref} testID="screens">
      <TextInput accessibilityLabel="Message" />
    </View>
  );
}

it('sets inert while hidden and takes it off when shown', () => {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  const screens = () => host.querySelector('[data-testid="screens"]')!;
  act(() => root.render(<Screens hidden />));
  expect(screens().hasAttribute('inert')).toBe(true);
  expect(screens().querySelector('input')).not.toBeNull(); // mounted, just inert
  act(() => root.render(<Screens hidden={false} />));
  expect(screens().hasAttribute('inert')).toBe(false);
  act(() => root.render(<Screens hidden />));
  expect(screens().hasAttribute('inert')).toBe(true); // a later check hides again
  act(() => root.unmount());
  host.remove();
});
