import Ionicons from '@expo/vector-icons/Ionicons';
import { useRouter } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { Screen } from '@/components/Screen';
import { MORE_TABS, tabHref } from '@/navigation';
import { useTheme } from '@/theme';

/** More (#74): the tabs that don't fit in the phone tab bar. */
export default function MoreScreen() {
  const t = useTheme();
  const router = useRouter();
  return (
    <Screen>
      <View style={styles.list}>
        {MORE_TABS.map((tab) => (
          <Pressable
            key={tab.name}
            accessibilityRole="link"
            accessibilityLabel={`Open ${tab.title}`}
            onPress={() => router.push(tabHref(tab.name) as never)}
            style={[styles.row, { borderColor: t.border }]}
          >
            <Ionicons name={tab.icon} size={22} color={t.text} />
            <Text style={[styles.label, { color: t.text }]}>{tab.title}</Text>
          </Pressable>
        ))}
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  list: { padding: 8 },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    paddingVertical: 14,
    paddingHorizontal: 8,
    borderBottomWidth: 1,
  },
  label: { fontSize: 16 },
});
