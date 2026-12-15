import { Tabs } from 'expo-router';
import { useCallback, useEffect, useRef } from 'react';
import { useWindowDimensions } from 'react-native';

import { useAuth } from '@/auth/AuthContext';
import { approvalsLabel, useApprovalsWaiting } from '@/badges';
import { inBar, MORE, TABS } from '@/navigation';
import { pageTitle, setDocumentTitle } from '@/pageTitle';
import { TabIcon } from '@/TabIcon';
import { railSelectedBackground, useTheme, WIDE_BREAKPOINT } from '@/theme';
import { useAssistantName } from '@/useAssistantName';

/**
 * Tab shell: a side rail with every tab on tablet and desktop widths; on
 * phones a bottom bar with Chat, Tasks, Approvals, Commitments and More, where
 * More lists the rest (#74, #390). Approvals shows how many wait. Hidden tabs stay routable (push links, sources).
 */
export default function TabsLayout() {
  const t = useTheme();
  const assistantName = useAssistantName();
  const { width } = useWindowDimensions();
  const wide = width >= WIDE_BREAKPOINT;
  const { call, state } = useAuth();
  const approvals = useApprovalsWaiting(call, state.status === 'signedIn' ? state.me.user_id : null);
  // The open tab names the browser tab (#382); Chat is the assistant itself.
  const open = useRef<string>('index');
  const titleOf = useCallback(
    (name: string) =>
      pageTitle(name === 'index' ? null : [...TABS, MORE].find((tab) => tab.name === name)?.title, assistantName),
    [assistantName],
  );
  useEffect(() => {
    setDocumentTitle(titleOf(open.current)); // the name loaded or changed
  }, [titleOf]);

  return (
    <Tabs
      screenListeners={({ route }) => ({
        focus: () => {
          open.current = route.name;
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
        tabBarLabelStyle: wide ? undefined : { fontSize: 10 },
        tabBarItemStyle: wide ? undefined : { paddingHorizontal: 0 },
        tabBarStyle: { backgroundColor: t.surface, borderColor: t.border },
        headerStyle: { backgroundColor: t.surface, borderBottomColor: t.border },
        headerTintColor: t.text,
        sceneStyle: { backgroundColor: t.background },
      }}
    >
      {[...TABS, MORE].map((tab) => (
        <Tabs.Screen
          key={tab.name}
          name={tab.name}
          options={{
            // Hide the button only. `href: null` would hide the route too: in
            // expo-router 58 navigating to it redirects to Chat (#78).
            ...(inBar(tab, wide)
              ? {}
              : { tabBarButton: () => null, tabBarItemStyle: { display: 'none' as const } }),
            // The Chat header carries the owner's chosen assistant name.
            title: tab.name === 'index' ? assistantName : tab.title,
            tabBarLabel: wide ? tab.title : tab.short,
            tabBarAccessibilityLabel: tab.name === 'approvals' ? approvalsLabel(approvals.waiting) : tab.title,
            ...(tab.name === 'approvals' && approvals.waiting > 0
              ? { tabBarBadge: approvals.waiting, tabBarBadgeStyle: { backgroundColor: t.danger, color: '#ffffff' } }
              : {}),
            tabBarIcon: ({ color, size }) => (
              <TabIcon name={tab.icon} color={typeof color === 'string' ? color : t.muted} size={size} />
            ),
          }}
        />
      ))}
    </Tabs>
  );
}
