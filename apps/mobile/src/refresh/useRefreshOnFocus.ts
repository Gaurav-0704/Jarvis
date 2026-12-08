/**
 * Reload a screen's data when it's opened again and when the app comes back
 * to the foreground (#76). Tabs stay mounted, and the iPhone Home Screen app
 * resumes from memory, so without this a screen shows what it loaded first.
 * On web, AppState follows the page's visibility. When an email check on
 * open (#349) finishes, only screens that show what a check changes (emails,
 * their items, the activity log) opt in with `afterEmailCheck` (#371).
 */
import { NavigationContext } from 'expo-router/react-navigation';
import { useContext, useEffect, useRef } from 'react';
import { AppState } from 'react-native';

import { onEmailChecked } from '@/google/emailCheck';

/** Whether the app is in the foreground (unknown counts as yes). */
const foreground = () => AppState.currentState !== 'background' && AppState.currentState !== 'inactive';

export interface RefreshOptions {
  /** Also refresh this often while the screen is open and the app is in the
   * foreground (threads, whose results arrive in the background). */
  everyMs?: number;
  /** Also refresh, if open, when an email check finishes. Only for screens
   * that show what a check writes: emails, their items, the activity log. */
  afterEmailCheck?: boolean;
}

export function useRefreshOnFocus(refresh: () => unknown, options: RefreshOptions = {}): void {
  const { everyMs, afterEmailCheck = false } = options;
  // Outside a navigator (a component rendered on its own) it counts as open.
  const navigation = useContext(NavigationContext);
  const latest = useRef(refresh);
  useEffect(() => {
    latest.current = refresh;
  });

  useEffect(() => {
    const run = () => void latest.current();
    let focused = navigation ? navigation.isFocused() : true;
    let timer: ReturnType<typeof setInterval> | undefined;
    const startTimer = () => {
      if (everyMs && !timer) {
        timer = setInterval(() => {
          if (focused && foreground()) run();
        }, everyMs);
      }
    };
    const stopTimer = () => {
      if (timer) clearInterval(timer);
      timer = undefined;
    };
    if (focused) startTimer();
    // The screen loads itself when it mounts; refresh on later openings.
    const offFocus = navigation?.addListener('focus', () => {
      focused = true;
      run();
      startTimer();
    });
    const offBlur = navigation?.addListener('blur', () => {
      focused = false;
      stopTimer();
    });
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active' && focused) run();
    });
    const offChecked = afterEmailCheck
      ? onEmailChecked(() => {
          if (focused) run();
        })
      : undefined;
    return () => {
      offChecked?.();
      offFocus?.();
      offBlur?.();
      sub?.remove();
      stopTimer();
    };
  }, [navigation, everyMs, afterEmailCheck]);
}
