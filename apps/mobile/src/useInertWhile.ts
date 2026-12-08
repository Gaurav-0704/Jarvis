/**
 * Web: the `inert` attribute on a view while `on` (react-native-web passes
 * no such prop through), so hidden content takes no focus or input (#384).
 * Runs after every render: the view mounts some renders after `on` turns
 * true. Does nothing on native.
 */
import { useEffect } from 'react';
import type { ComponentRef, RefObject } from 'react';
import { Platform } from 'react-native';
import type { View } from 'react-native';

export function useInertWhile(ref: RefObject<ComponentRef<typeof View> | null>, on: boolean) {
  useEffect(() => {
    const node = ref.current as unknown as Partial<HTMLElement> | null;
    if (Platform.OS !== 'web' || typeof node?.toggleAttribute !== 'function') return;
    node.toggleAttribute('inert', on);
  });
}
