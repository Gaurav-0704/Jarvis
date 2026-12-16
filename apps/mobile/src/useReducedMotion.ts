/**
 * Whether the owner asked the system for reduced motion: the OS setting on
 * native, `prefers-reduced-motion` on the web. Under it nothing moves;
 * changes are instant or cross-fade (Phase 12, Direction B).
 *
 * On native the OS answers asynchronously, so the answer is cached for the
 * whole app (read once at start by `primeReducedMotion`), and until it is
 * known the hook says "reduced": nothing animates rather than hiding a card
 * and snapping it back in (#648 review).
 */
import { useEffect, useState } from 'react';
import { AccessibilityInfo, Platform } from 'react-native';

const QUERY = '(prefers-reduced-motion: reduce)';

function webQuery(): MediaQueryList | null {
  if (Platform.OS !== 'web' || typeof window === 'undefined' || !window.matchMedia) return null;
  return window.matchMedia(QUERY);
}

/** The native setting once known; null before the OS has answered. */
let cached: boolean | null = null;

/** Read the native setting once, at app start, so screens mount knowing it. */
export function primeReducedMotion(): Promise<boolean> {
  return AccessibilityInfo.isReduceMotionEnabled()
    .then((v) => {
      cached = v;
      return v;
    })
    .catch(() => {
      cached = false;
      return false;
    });
}

/** For tests: forget the cached native answer. */
export function resetReducedMotionCache(): void {
  cached = null;
}

function initial(): boolean {
  const mq = webQuery();
  if (mq) return mq.matches;
  return cached ?? true; // not known yet: don't animate
}

export function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(initial);
  useEffect(() => {
    const mq = webQuery();
    if (mq) {
      const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
      mq.addEventListener?.('change', onChange);
      return () => mq.removeEventListener?.('change', onChange);
    }
    let live = true;
    if (cached === null) {
      void primeReducedMotion().then((v) => {
        if (live) setReduced(v);
      });
    }
    const sub = AccessibilityInfo.addEventListener('reduceMotionChanged', (v: boolean) => {
      cached = v;
      setReduced(v);
    });
    return () => {
      live = false;
      sub?.remove();
    };
  }, []);
  return reduced;
}
