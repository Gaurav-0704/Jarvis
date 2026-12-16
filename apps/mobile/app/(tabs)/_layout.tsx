import { Tabs } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Platform, useWindowDimensions } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { useAuth } from '@/auth/AuthContext';
import { approvalsLabel, useApprovalsWaiting } from '@/badges';
import { BackButton } from '@/components/BackFallback';
import { EmailCheckStatus } from '@/google/emailCheck';
import { TabPill } from '@/motion/TabPill';
import { backTo, inBar, MORE, TABS } from '@/navigation';
import { pageTitle, setDocumentTitle } from '@/pageTitle';
import { TabIcon } from '@/TabIcon';
import { railSelectedBackground, useTheme, WIDE_BREAKPOINT } from '@/theme';
import { space, type } from '@/themeTokens';
import { useAssistantName } from '@/useAssistantName';

/** Glass is web-only here (Direction B): a blur behind the bar, at most
 * two glass layers on screen (the bar and an open sheet). */
const GLASS = Platform.OS === 'web' ? ({ backdropFilter: 'blur(20px)' } as object) : {};

/** The phone bar's tabs, in order. */
const BAR_TABS = [...TABS, MORE].filter((tab) => inBar(tab, false));

/** Where the phone bar's pill sits for the open tab: on it, or on the bar
 * tab it was opened from (More, or Tasks for Commitments); null for none. */
export function pillIndex(open: string): number | null {
  const at = BAR_TABS.findIndex((tab) => tab.name === open);
  if (at >= 0) return at;
  const parent = backTo(open);
  const via = parent ? BAR_TABS.findIndex((tab) => tab.name === parent) : -1;
  return via >= 0 ? via : null;
}

/** The phone bar's height above the home indicator. */
export const BAR_HEIGHT = 60;

/**
 * Tab shell: a side rail with every tab on tablet and desktop widths; on
 * phones a bottom bar with Today, Chat, Approvals, Tasks and More, where
 * More lists the rest in groups (Phase 12 D3). Today opens the app (D2).
 * Approvals shows how many wait. Hidden tabs stay routable (push links,
 * sources). A More screen on a phone has Back to More (#623).
 */
export default function TabsLayout() {
  const t = useTheme();
  const assistantName = useAssistantName();
  const { width } = useWindowDimensions();
  const wide = width >= WIDE_BREAKPOINT;
  const insets = useSafeAreaInsets();
  const { call, state } = useAuth();
  const approvals = useApprovalsWaiting(call, state.status === 'signedIn' ? state.me.user_id : null);
  // The open tab names the browser tab (#382); Chat is the assistant itself.
  const open = useRef<string>('index');
  // The same, as state, for the bar's sliding pill.
  const [focused, setFocused] = useState('index');
  const titleOf = useCallback(
    (name: string) =>
      pageTitle(
        name === 'chat' ? null : [...TABS, MORE].find((tab) => tab.name === name)?.title,
        assistantName,
      ),
    [assistantName],
  );
  useEffect(() => {
    setDocumentTitle(titleOf(open.current)); // the name loaded or changed
  }, [titleOf]);

  return (
    <Tabs
      // Back (and the browser's back) returns to the tab opened before,
      // so a screen opened from More goes back to More (#623).
      backBehavior="history"
      screenListeners={({ route }) => ({
        focus: () => {
          open.current = route.name;
          setFocused(route.name);
          setDocumentTitle(titleOf(route.name));
          approvals.reload();
        },
      })}
      screenOptions={{
        tabBarPosition: wide ? 'left' : 'bottom',
        tabBarLabelPosition: wide ? 'beside-icon' : 'below-icon',
        tabBarActiveTintColor: t.primary,
        // The library's sidebar default is its own blue, under our blue label (#557).
        tabBarActiveBackgroundColor: wide ? railSelectedBackground(t) : undefined,
        tabBarInactiveTintColor: t.muted,
        // 11 pt at least (F3), the type scale's smallest step.
        tabBarLabelStyle: wide ? undefined : { ...type.micro, lineHeight: 13 },
        tabBarItemStyle: wide ? undefined : { paddingHorizontal: 0, paddingVertical: space.xs },
        // The pill slides behind the open tab (slice 6); the rail keeps its row highlight.
        tabBarBackground: wide
          ? undefined
          : () => <TabPill index={pillIndex(focused)} count={BAR_TABS.length} />,
        tabBarStyle: wide
          ? { backgroundColor: t.surface, borderColor: t.border }
          : {
              backgroundColor: t.glass,
              borderTopColor: t.glassRim,
              // Room for the icon and an 11 pt label (the library's 49 cut it off).
              height: BAR_HEIGHT + insets.bottom,
              ...GLASS,
            },
        headerStyle: { backgroundColor: t.surface, borderBottomColor: t.border },
        headerTitleStyle: { ...type.headline, color: t.text },
        headerTintColor: t.text,
        // Checking email shows here, not as a strip over every screen (F14).
        headerRight: () => <EmailCheckStatus />,
        sceneStyle: { backgroundColor: t.background },
      }}
    >
      {[...TABS, MORE].map((tab) => {
        const parent = wide ? null : backTo(tab.name);
        return (
          <Tabs.Screen
            key={tab.name}
            name={tab.name}
            options={{
              // Hide the button only. `href: null` would hide the route too: in
              // expo-router 58 navigating to it redirects to the first tab (#78).
              ...(inBar(tab, wide)
                ? {}
                : { tabBarButton: () => null, tabBarItemStyle: { display: 'none' as const } }),
              ...(parent ? { headerLeft: () => <BackButton parent={`/${parent}`} /> } : {}),
              // The Chat header carries the owner's chosen assistant name.
              title: tab.name === 'chat' ? assistantName : tab.title,
              tabBarLabel: wide ? tab.title : tab.short,
              tabBarAccessibilityLabel:
                tab.name === 'approvals' ? approvalsLabel(approvals.waiting) : tab.title,
              ...(tab.name === 'approvals' && approvals.waiting > 0
                ? {
                    tabBarBadge: approvals.waiting,
                    tabBarBadgeStyle: { backgroundColor: t.danger, color: '#ffffff' },
                  }
                : {}),
              tabBarIcon: ({ color, size }) => (
                <TabIcon name={tab.icon} color={typeof color === 'string' ? color : t.muted} size={size} />
              ),
            }}
          />
        );
      })}
    </Tabs>
  );
}
