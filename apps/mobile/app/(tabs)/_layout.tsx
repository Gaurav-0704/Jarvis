import Ionicons from '@expo/vector-icons/Ionicons';
import { Tabs } from 'expo-router';
import { useWindowDimensions } from 'react-native';

import { inBar, MORE, TABS } from '@/navigation';
import { useTheme, WIDE_BREAKPOINT } from '@/theme';
import { useAssistantName } from '@/useAssistantName';

/**
 * Tab shell: a side rail with every tab on tablet and desktop widths; on
 * phones a bottom bar with Chat, Tasks, Commitments, People and More, where
 * More lists the rest (#74). Hidden tabs stay routable (push links, sources).
 */
export default function TabsLayout() {
  const t = useTheme();
  const assistantName = useAssistantName();
  const { width } = useWindowDimensions();
  const wide = width >= WIDE_BREAKPOINT;

  return (
    <Tabs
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
            href: inBar(tab, wide) ? undefined : null,
            // The Chat header carries the owner's chosen assistant name.
            title: tab.name === 'index' ? assistantName : tab.title,
            tabBarLabel: wide ? tab.title : tab.short,
            tabBarAccessibilityLabel: tab.title,
            tabBarIcon: ({ color, size }) => (
              <Ionicons name={tab.icon} color={typeof color === 'string' ? color : t.muted} size={size} />
            ),
          }}
        />
      ))}
    </Tabs>
  );
}
