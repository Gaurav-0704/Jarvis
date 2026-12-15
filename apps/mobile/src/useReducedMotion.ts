/**
 * Whether the owner asked the system for reduced motion: the OS setting on
 * native, `prefers-reduced-motion` on the web. Under it nothing moves;
 * changes are instant or cross-fade (Phase 12, Direction B).
 */
import { useEffect, useState } from 'react';
import { AccessibilityInfo, Platform } from 'react-native';

const QUERY = '(prefers-reduced-motion: reduce)';

function webQuery(): MediaQueryList | null {
  if (Platform.OS !== 'web' || typeof window === 'undefined' || !window.matchMedia) return null;
  return window.matchMedia(QUERY);
}

export function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(() => webQuery()?.matches ?? false);
  useEffect(() => {
    const mq = webQuery();
    if (mq) {
      const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
      mq.addEventListener?.('change', onChange);
      return () => mq.removeEventListener?.('change', onChange);
    }
    let live = true;
    void AccessibilityInfo.isReduceMotionEnabled()
      .then((v) => {
        if (live) setReduced(v);
      })
      .catch(() => undefined);
    const sub = AccessibilityInfo.addEventListener('reduceMotionChanged', setReduced);
    return () => {
      live = false;
      sub?.remove();
    };
  }, []);
  return reduced;
}
