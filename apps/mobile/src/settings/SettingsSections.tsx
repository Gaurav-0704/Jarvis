/**
 * The Settings groups (Phase 12 slice 5, D9; F8, F9). Settings opens on a
 * short grouped list; each group is its own page:
 *
 * - **Security & control** first: the Guardian report, the kill switch,
 *   stop all outbound, devices, recovery codes, emergency alerts, and a
 *   link to Activity.
 * - **Assistant:** name, time zone, ask before spending, model spend.
 * - **Connections:** Gmail, email reading, notifications.
 * - **Developer:** the verifier eval (staging with developer tools only).
 *
 * The controls are the same components as before, with the same checks
 * (passkey step-ups, confirmations); only where they live changed.
 */
import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { ScrollView, StyleSheet, Switch, Text, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { Device, UserSettings } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { LinkDevice } from '@/auth/LinkDevice';
import { RecoveryCodes } from '@/auth/RecoveryCodes';
import { Button } from '@/components/Button';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { Group } from '@/components/Group';
import { ListRow } from '@/components/ListRow';
import { EmergencyCalls } from '@/emergency/EmergencyCalls';
import { formatDateTime } from '@/format';
import { EmailReading } from '@/google/EmailReading';
import { GoogleSettings } from '@/google/GoogleSettings';
import { OutboundSwitch } from '@/google/OutboundSwitch';
import { tabHref } from '@/navigation';
import { PushSettings } from '@/push/PushSettings';
import { SecurityReport } from '@/security/SecurityReport';
import { isValidAssistantName, NAME_CHARACTERS_MESSAGE, plainPunctuation } from '@/settings';
import { AskFirst } from '@/spend/AskFirst';
import { SpendSummary, TimeZoneSetting } from '@/spend/SpendAndZone';
import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';
import { useAssistantName } from '@/useAssistantName';
import { VerifierEval } from '@/verifier/VerifierEval';

export type SectionName = 'security' | 'assistant' | 'connections' | 'developer';

/** The groups, in order, with what each holds (the home list's subtitles). */
export const SECTIONS: { name: SectionName; title: string; holds: string }[] = [
  {
    name: 'security',
    title: 'Security & control',
    holds: 'Guardian report, kill switch, stop outbound, devices, recovery codes, emergency alerts',
  },
  { name: 'assistant', title: 'Assistant', holds: 'Name, time zone, ask before spending, model spend' },
  { name: 'connections', title: 'Connections', holds: 'Gmail, email reading, notifications' },
  { name: 'developer', title: 'Developer', holds: 'Verifier eval (staging only)' },
];

export function isSection(name: unknown): name is SectionName {
  return SECTIONS.some((s) => s.name === name);
}

/** Said when the browser already holds a passkey for this account (#628). */
export const PASSKEY_EXISTS =
  'This browser already has a passkey for your account. To add another, use Link a new device on the other device.';

export function messageFor(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 409) return "That's your only device. Add another passkey before revoking it.";
    if (err.status === 422) return NAME_CHARACTERS_MESSAGE;
    if (err.status === 403) return "Your passkey check expired. Confirm it's you again, then retry.";
    if (err.status === 400) {
      return 'The new passkey was not accepted: it may already be registered on this device. Try again, or link the other device instead.';
    }
    return `The server returned an error (${err.status}).`;
  }
  if (err instanceof Error && err.name === 'NotAllowedError') {
    return 'The passkey prompt was cancelled or timed out. Nothing was changed.';
  }
  // The browser's own text ("...already registered with the relying party")
  // is never shown (#628).
  if (err instanceof Error && err.name === 'InvalidStateError') return PASSKEY_EXISTS;
  return err instanceof Error ? err.message : 'Something went wrong.';
}

/** Shared by the pages: a notice line and a busy flag around each action. */
function useRun() {
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  async function run(action: () => Promise<string>) {
    setBusy(true);
    setNotice(null);
    try {
      setNotice({ text: await action(), error: false });
    } catch (err) {
      setNotice({ text: messageFor(err), error: true });
    } finally {
      setBusy(false);
    }
  }
  return { notice, setNotice, busy, run };
}

type SetNotice = (n: { text: string; error: boolean }) => void;

/** Settings (and, for Security, devices), loaded once by the pages that
 * show them; Connections and Developer load neither (#645 review). */
function useSettingsData(setNotice: SetNotice, withDevices: boolean) {
  const { call } = useAuth();
  const [settings, setSettings] = useState<UserSettings | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const fetchAll = useCallback(
    (): Promise<[UserSettings, Device[]]> =>
      Promise.all([
        call((api) => api.settings()),
        withDevices ? call((api) => api.devices()) : Promise.resolve([] as Device[]),
      ]),
    [call, withDevices],
  );
  const apply = useCallback(([s, d]: [UserSettings, Device[]]) => {
    setSettings(s);
    setDevices(d);
  }, []);
  const load = useCallback(async () => apply(await fetchAll()), [apply, fetchAll]);
  useEffect(() => {
    let active = true;
    fetchAll()
      .then((result) => active && apply(result))
      .catch((err: unknown) => active && setNotice({ text: messageFor(err), error: true }));
    return () => {
      active = false;
    };
  }, [fetchAll, apply, setNotice]);
  return { settings, setSettings, devices, load };
}

/** One group's page. */
export function SettingsSection({ section }: { section: SectionName }) {
  const t = useTheme();
  const { notice, setNotice, busy, run } = useRun();
  return (
    <ScrollView contentContainerStyle={styles.content}>
      {notice && (
        <Text
          accessibilityRole={notice.error ? 'alert' : 'text'}
          style={{ color: notice.error ? t.danger : t.muted }}
        >
          {notice.text}
        </Text>
      )}
      {section === 'security' && <SecurityPage setNotice={setNotice} busy={busy} run={run} />}
      {section === 'assistant' && <AssistantPage setNotice={setNotice} busy={busy} run={run} />}
      {section === 'connections' && <ConnectionsPage />}
      {section === 'developer' && <DeveloperPage />}
    </ScrollView>
  );
}

type Run = (action: () => Promise<string>) => Promise<void>;

function SecurityPage({ setNotice, busy, run }: { setNotice: SetNotice; busy: boolean; run: Run }) {
  const t = useTheme();
  const router = useRouter();
  const { call, refresh, addPasskey } = useAuth();
  const { settings, setSettings, devices, load } = useSettingsData(setNotice, true);
  const [newDevice, setNewDevice] = useState('');
  const [securityVersion, setSecurityVersion] = useState(0);
  return (
    <>
      <Section
        title="Guardian report"
        help="What the Guardian noticed. It only tells you; you decide what to do."
      >
        <SecurityReport version={securityVersion} />
      </Section>

      <Section
        title="Kill switch"
        help="When on, every agent action is blocked. Turning it off needs a passkey check."
      >
        <View style={styles.row}>
          <Text style={[type.body, styles.grow, { color: t.text }]}>
            {settings?.kill_switch ? 'On: agents are stopped' : 'Off: agents may propose actions'}
          </Text>
          <Switch
            accessibilityLabel="Kill switch"
            value={settings?.kill_switch ?? true}
            disabled={busy || settings === null}
            onValueChange={(on) =>
              run(async () => {
                setSettings(await call((api) => api.setKillSwitch(on)));
                setSecurityVersion((v) => v + 1);
                // The server ended kept sessions (ADR 0041): drop this
                // device's stored copy too.
                if (on) await refresh().catch(() => undefined);
                return on ? 'Kill switch on. Agents are stopped.' : 'Kill switch off.';
              })
            }
          />
        </View>
      </Section>

      <Section
        title="Stop all outbound"
        help="When on, nothing leaves: no drafts, no calendar events, even ones you already approved. Agents keep working and proposing. Turning it off needs a passkey check."
      >
        <OutboundSwitch />
      </Section>

      <Section
        title="Devices"
        help="Each device holds its own passkey. To add a phone or another computer, link it below. Adding or revoking a passkey needs a passkey check."
      >
        {devices
          .filter((d) => !d.revoked_at)
          .map((d) => (
            <Card key={d.id}>
              <CardTitle>
                {d.name}
                {d.current ? ' (this device)' : ''}
              </CardTitle>
              <CardMeta>
                Added {formatDateTime(d.created_at)}
                {d.last_used_at ? ` · last used ${formatDateTime(d.last_used_at)}` : ''}
              </CardMeta>
              {!d.current && (
                <Button
                  label={`Revoke ${d.name}`}
                  tone="danger"
                  disabled={busy}
                  onPress={() =>
                    run(async () => {
                      await call((api) => api.revokeDevice(d.id));
                      await load();
                      setSecurityVersion((v) => v + 1);
                      return `${d.name} revoked.`;
                    })
                  }
                />
              )}
            </Card>
          ))}
        <LinkDevice
          onLinked={() => {
            void load();
            setSecurityVersion((v) => v + 1);
          }}
        />
        <Text style={[type.callout, { color: t.muted }]}>
          Add a passkey on this device: step 1, confirm it&apos;s you; step 2, create the new passkey (your
          browser or system asks). For another device, use Link a new device instead.
        </Text>
        {/* Wraps so the button drops under the name on a phone (#558). */}
        <View style={[styles.row, styles.wrap]}>
          <TextInput
            accessibilityLabel="Name for the new passkey on this device"
            placeholder="Name, e.g. Laptop (work profile)"
            placeholderTextColor={t.muted}
            value={newDevice}
            maxLength={100}
            onChangeText={setNewDevice}
            style={[styles.input, styles.wrapGrow, { color: t.text, borderColor: t.controlBorder }]}
          />
          <Button
            label="Add a passkey on this device"
            disabled={busy || !newDevice.trim()}
            onPress={() =>
              run(async () => {
                const added = newDevice.trim();
                await addPasskey(added);
                setNewDevice('');
                await load();
                setSecurityVersion((v) => v + 1);
                return `Passkey added for ${added}.`;
              })
            }
          />
        </View>
      </Section>

      <Section
        title="Recovery codes"
        help="If you lose every passkey, a recovery code lets you sign in and create a new one. Creating or replacing codes needs a passkey check; a new set cancels the old one."
      >
        <RecoveryCodes />
      </Section>

      <Section
        title="Emergency alerts"
        help="When a serious security alert goes unanswered, it is pushed again and again until you mark it as seen. Phone calls to your own number are optional and off unless turned on."
      >
        <EmergencyCalls />
      </Section>

      <Group>
        <ListRow
          title="Activity"
          subtitle="Everything that happened, written by the system, newest first"
          accessibilityRole="link"
          accessibilityLabel="Open Activity"
          onPress={() => router.push(tabHref('activity') as never)}
          last
        />
      </Group>
    </>
  );
}

function AssistantPage({ setNotice, busy, run }: { setNotice: SetNotice; busy: boolean; run: Run }) {
  const t = useTheme();
  const assistantName = useAssistantName();
  const { call, refresh } = useAuth();
  const { settings, setSettings } = useSettingsData(setNotice, false);
  // The field starts from the saved name once it loads; after that it's the owner's.
  const [edited, setEdited] = useState<string | null>(null);
  const name = edited ?? settings?.assistant_name ?? '';
  const trimmed = name.trim();
  const nameValid = isValidAssistantName(trimmed);
  // The server stores curly apostrophes and dashes plain (#528).
  const nameChanged = settings !== null && plainPunctuation(trimmed) !== settings.assistant_name;
  return (
    <>
      <Section title="Assistant name">
        <TextInput
          accessibilityLabel="Assistant name"
          value={name}
          maxLength={64}
          onChangeText={setEdited}
          style={[styles.input, { color: t.text, borderColor: nameValid ? t.controlBorder : t.danger }]}
        />
        <Button
          label="Save name"
          disabled={busy || !nameValid || !nameChanged}
          onPress={() =>
            run(async () => {
              const saved = await call((api) => api.updateSettings(trimmed));
              setSettings(saved);
              setEdited(saved.assistant_name);
              await refresh();
              return 'Name saved.';
            })
          }
        />
      </Section>

      <Section
        title="Time zone"
        help="Briefs, nudges and due dates follow it. An IANA name, e.g. America/New_York."
      >
        {settings && <TimeZoneSetting key={settings.time_zone} settings={settings} onSaved={setSettings} />}
      </Section>

      <Section
        title="Ask before spending"
        help="Every plan says the most its reply can cost. Above this amount, nothing runs until you tap Go ahead. Raising it needs a passkey check."
      >
        <AskFirst assistantName={assistantName} />
      </Section>

      <Section
        title="Model spend"
        help="Model calls stop when a cap is reached. Days and months follow your time zone."
      >
        <SpendSummary />
      </Section>
    </>
  );
}

function ConnectionsPage() {
  const assistantName = useAssistantName();
  return (
    <>
      <Section
        title="Gmail"
        help="Reads your inbox: bills, meeting invites, orders and deadlines go on your checklist. Once connected, drafts and the assistant’s calendar can be turned on from the web app. Connecting needs a passkey check; disconnecting deletes everything synced."
      >
        <GoogleSettings />
      </Section>
      <Section
        title="Email reading"
        help="Promotions and Social mail is kept but never read. Raising the limit needs a passkey check."
      >
        <EmailReading assistantName={assistantName} />
      </Section>
      <Section title="Notifications">
        <PushSettings />
      </Section>
    </>
  );
}

function DeveloperPage() {
  const t = useTheme();
  const { call } = useAuth();
  const [shown, setShown] = useState<boolean | null>(null);
  useEffect(() => {
    let active = true;
    call((api) => api.verifierEvalAvailable())
      .then((r) => active && setShown(r.available))
      .catch(() => active && setShown(false));
    return () => {
      active = false;
    };
  }, [call]);
  if (shown === false) {
    return (
      <Text style={[type.callout, { color: t.muted }]}>
        Developer tools are off on this server. They are only on staging.
      </Text>
    );
  }
  if (shown === null) return null;
  return (
    <Section
      title="Verifier eval (developer, staging only)"
      help="Measures how often each verifier model catches seeded errors in synthetic results. Staging only; needs a passkey check; costs a few dollars of model budget."
    >
      <VerifierEval />
    </Section>
  );
}

export function Section({ title, help, children }: { title: string; help?: string; children: ReactNode }) {
  const t = useTheme();
  return (
    <View style={[styles.section, { backgroundColor: t.surface, borderColor: t.border }]}>
      <Text accessibilityRole="header" style={[type.headline, { color: t.text }]}>
        {title}
      </Text>
      {help ? <Text style={[type.callout, { color: t.muted }]}>{help}</Text> : null}
      {children}
    </View>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.lg, gap: space.lg },
  section: { gap: space.sm, padding: space.lg, borderWidth: 1, borderRadius: radius.card },
  row: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: space.sm },
  input: {
    borderWidth: 1,
    borderRadius: radius.control,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    ...type.body,
  },
  grow: { flex: 1 },
  wrap: { flexWrap: 'wrap' },
  wrapGrow: { flexGrow: 1, flexBasis: 200 },
});
