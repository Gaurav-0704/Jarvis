import Ionicons from '@expo/vector-icons/Ionicons';
import { Tabs } from 'expo-router';
import { useWindowDimensions } from 'react-native';

import { useAuth } from '@/auth/AuthContext';
import { approvalsLabel, useApprovalsWaiting } from '@/badges';
import { inBar, MORE, TABS } from '@/navigation';
import { useTheme, WIDE_BREAKPOINT } from '@/theme';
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

  return (
    <Tabs
      screenListeners={{ focus: approvals.reload }}
      screenOptions={{
        tabBarPosition: wide ? 'left' : 'bottom',
        tabBarLabelPosition: wide ? 'beside-icon' : 'below-icon',
        tabBarActiveTintColor: t.primary,
        tabBarInactiveTintColor: t.muted,
        tabBarLabelStyle: wide ? undefined : { fontSize: 10 },
        tabBarItemStyle: wide ? undefined : { paddingHorizontal: 0 },
        tabBarStyle: { backgroundColor: t.surface, borderColor: t.border },
        headerStyle: { backgroundColor: t.surface },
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
              <Ionicons name={tab.icon} color={typeof color === 'string' ? color : t.muted} size={size} />
            ),
          }}
        />
      ))}
    </Tabs>
  );
}
