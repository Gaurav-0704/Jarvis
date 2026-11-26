/**
 * Pull-to-refresh that works in the web app too (#76). React Native's
 * RefreshControl is used on iOS and Android; react-native-web renders it as a
 * plain View with no gesture, so on the web (including the iPhone Home Screen
 * app) a touch pull at the top of the list triggers the refresh instead.
 */
import { createElement, useRef, useState } from 'react';
import type { ReactElement } from 'react';
import type { GestureResponderEvent, NativeScrollEvent, NativeSyntheticEvent } from 'react-native';
import { Platform, RefreshControl, Text } from 'react-native';

/** How far (px) to pull before letting go refreshes. */
export const PULL_DISTANCE = 70;

export interface PullProps {
  refreshControl?: ReactElement;
  onScroll?(e: NativeSyntheticEvent<NativeScrollEvent>): void;
  onTouchStart?(e: GestureResponderEvent): void;
  onTouchMove?(e: GestureResponderEvent): void;
  onTouchEnd?(): void;
  scrollEventThrottle?: number;
}

export interface Pull {
  /** Spread onto the FlatList / SectionList. */
  props: PullProps;
  /** "Release to refresh" / "Refreshing…" on the web; null otherwise. */
  indicator: ReactElement | null;
}

export function usePullToRefresh(
  refresh: () => Promise<void>,
  refreshing: boolean,
  web: boolean = Platform.OS === 'web',
): Pull {
  const top = useRef(true);
  const startY = useRef<number | null>(null);
  const [pulled, setPulled] = useState(0);

  if (!web) {
    return {
      props: {
        refreshControl: createElement(RefreshControl, {
          refreshing,
          onRefresh: () => void refresh(),
        }),
      },
      indicator: null,
    };
  }

  const y = (e: GestureResponderEvent) => e.nativeEvent.touches?.[0]?.pageY ?? e.nativeEvent.pageY;
  const props: PullProps = {
    scrollEventThrottle: 32,
    onScroll: (e) => {
      top.current = e.nativeEvent.contentOffset.y <= 0;
    },
    onTouchStart: (e) => {
      startY.current = top.current ? y(e) : null;
    },
    onTouchMove: (e) => {
      if (startY.current === null) return;
      setPulled(Math.max(0, y(e) - startY.current));
    },
    onTouchEnd: () => {
      const far = pulled >= PULL_DISTANCE;
      startY.current = null;
      setPulled(0);
      if (far && !refreshing) void refresh();
    },
  };
  const label = refreshing
    ? 'Refreshing…'
    : pulled >= PULL_DISTANCE
      ? 'Release to refresh'
      : pulled > 10
        ? 'Pull to refresh'
        : null;
  const indicator = label
    ? createElement(
        Text,
        { accessibilityRole: 'progressbar', style: { textAlign: 'center', padding: 8, opacity: 0.7 } },
        label,
      )
    : null;
  return { props, indicator };
}
