import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { AppearanceSetting } from '@/AppearanceSetting';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Badge, Card } from '@/components/Card';
import { Group } from '@/components/Group';
import { ListRow } from '@/components/ListRow';
import { Screen } from '@/components/Screen';
import { appHref } from '@/navigation';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { SECTIONS } from '@/settings/SettingsSections';
import { useTheme } from '@/theme';
import { guardianState } from '@/today/today';
import type { Guardian } from '@/today/today';
import { space, type } from '@/themeTokens';

const TONE = { calm: 'ok', notice: 'warn', alert: 'danger' } as const;
const LEVEL = { calm: 'Calm', notice: 'Notice', alert: 'Alert' } as const;

/** The Guardian's state, from the same reads Today uses. */
function useGuardian(): { guardian: Guardian | null; failed: boolean } {
  const { call } = useAuth();
  const [guardian, setGuardian] = useState<Guardian | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(
    () =>
      Promise.all([call((api) => api.securityReport()), call((api) => api.outbound())]).then(
        ([r, o]) => {
          setGuardian({
            open_findings: r.open_findings,
            kill_switch: r.kill_switch,
            audit_log_ok: r.audit_log_ok,
            outbound_stopped: o.stopped,
          });
          setFailed(false);
        },
        () => setFailed(true),
      ),
    [call],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);
  return { guardian, failed };
}

/** Settings (Phase 12 D9): the Guardian first, then the groups, each its
 * own page. Security & control leads (F8, F9). */
export default function SettingsScreen() {
  const t = useTheme();
  const router = useRouter();
  const { call, signOut } = useAuth();
  const { guardian, failed } = useGuardian();
  const [developer, setDeveloper] = useState(false);
  useEffect(() => {
    let active = true;
    call((api) => api.verifierEvalAvailable())
      .then((r) => active && setDeveloper(r.available))
      .catch(() => active && setDeveloper(false));
    return () => {
      active = false;
    };
  }, [call]);
  const state = guardian ? guardianState(guardian) : null;
  const open = (name: string) => router.push(appHref(`/settings/${name}`) as never);
  const sections = SECTIONS.filter((s) => s.name !== 'developer' || developer);

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.page}>
        <Card
          level={2}
          onPress={() => open('security')}
          accessibilityLabel={`Guardian: ${state ? state.text : failed ? 'couldn’t load the report' : 'checking'}. Open Security & control`}
        >
          <Text style={[type.micro, { color: t.muted }]}>GUARDIAN</Text>
          <Text style={[type.title, { color: t.text }]}>
            {state ? state.text : failed ? 'Couldn’t load the Guardian’s report' : 'Checking…'}
          </Text>
          {state && <Badge label={LEVEL[state.level]} tone={TONE[state.level]} />}
        </Card>

        <Group>
          {sections.map((s, i) => (
            <ListRow
              key={s.name}
              title={s.title}
              subtitle={s.holds}
              accessibilityRole="link"
              accessibilityLabel={`Open ${s.title}`}
              onPress={() => open(s.name)}
              last={i === sections.length - 1}
            />
          ))}
        </Group>

        <Group title="This device">
          <View style={[styles.inset, { borderBottomColor: t.border }]}>
            <Text style={[type.body, { color: t.text }]}>Appearance</Text>
            <Text style={[type.caption, { color: t.muted }]}>
              Light, dark, or follow this device’s setting. Saved on this device only.
            </Text>
            <AppearanceSetting />
          </View>
          <View style={styles.inset}>
            <Button label="Sign out" tone="secondary" onPress={() => void signOut()} />
          </View>
        </Group>
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  page: { padding: space.lg, gap: space.xl },
  inset: { padding: space.lg, gap: space.sm, borderBottomWidth: StyleSheet.hairlineWidth },
});
