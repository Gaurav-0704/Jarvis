import Ionicons from '@expo/vector-icons/Ionicons';
import { Tabs } from 'expo-router';
import { useWindowDimensions } from 'react-native';

import { TABS } from '@/navigation';
import { useTheme, WIDE_BREAKPOINT } from '@/theme';
import { useAssistantName } from '@/useAssistantName';

/** Tab shell: bottom bar on phones, side rail on tablet and desktop widths. */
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
      {TABS.map((tab) => (
        <Tabs.Screen
          key={tab.name}
          name={tab.name}
          options={{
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
