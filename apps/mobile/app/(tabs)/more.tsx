import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text } from 'react-native';

import type { ApiClient, Page } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Group } from '@/components/Group';
import { Screen } from '@/components/Screen';
import { ListRow } from '@/components/ListRow';
import { MORE_GROUPS, tabHref } from '@/navigation';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { TabIcon } from '@/TabIcon';
import { useTheme } from '@/theme';
import { space, tabularNumbers, type } from '@/themeTokens';

/** What a count says: "3", or "20+" when there's another page. */
export function countText(page: Pick<Page<unknown>, 'items' | 'next_cursor'>): string | null {
  if (page.items.length === 0) return null;
  return `${page.items.length}${page.next_cursor ? '+' : ''}`;
}

/** The counts More shows (Phase 12, F2): what waits on each screen. Reads
 * only; none of these marks anything seen. A count that can't load is left out. */
export async function loadCounts(api: ApiClient): Promise<Record<string, string>> {
  const part = <T,>(f: () => Promise<T>) => Promise.resolve().then(f);
  const [drafts, engineering, report] = await Promise.allSettled([
    part(() => api.drafts()),
    part(() => api.engineeringItems(null, 'draft')),
    part(() => api.securityReport()),
  ]);
  const out: Record<string, string> = {};
  const add = (name: string, text: string | null) => {
    if (text) out[name] = text;
  };
  if (drafts.status === 'fulfilled') add('drafts', countText(drafts.value));
  if (engineering.status === 'fulfilled') add('engineering', countText(engineering.value));
  if (report.status === 'fulfilled' && report.value.open_findings > 0)
    add('settings', String(report.value.open_findings));
  return out;
}

const WAITING_ONE: Record<string, string> = {
  drafts: 'draft',
  engineering: 'draft to file',
  settings: 'finding to review',
};
const WAITING: Record<string, string> = {
  drafts: 'drafts',
  engineering: 'drafts to file',
  settings: 'findings to review',
};

/** More (#74, Phase 12): the tabs that don't fit in the phone bar, in groups,
 * with what waits on each. */
export default function MoreScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call } = useAuth();
  const [counts, setCounts] = useState<Record<string, string>>({});
  const load = useCallback(() => call(loadCounts).then(setCounts, () => undefined), [call]);
  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.page}>
        {MORE_GROUPS.map((group) => (
          <Group key={group.title} title={group.title}>
            {group.tabs.map((tab, i) => {
              const n = counts[tab.name];
              return (
                <ListRow
                  key={tab.name}
                  leading={<TabIcon name={tab.icon} size={22} color={t.primary} />}
                  title={tab.title}
                  accessibilityLabel={`Open ${tab.title}${n ? `, ${n} ${n === '1' ? WAITING_ONE[tab.name] : WAITING[tab.name]}` : ''}`}
                  accessibilityRole="link"
                  trailing={
                    n ? (
                      <Text style={[type.callout, tabularNumbers, { color: t.muted }]}>{n}</Text>
                    ) : undefined
                  }
                  onPress={() => router.push(tabHref(tab.name) as never)}
                  last={i === group.tabs.length - 1}
                />
              );
            })}
          </Group>
        ))}
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  page: { padding: space.lg, gap: space.xl },
});
