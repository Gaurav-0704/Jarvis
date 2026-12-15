import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Switch, Text, TextInput, View } from 'react-native';
import type { ReactNode } from 'react';

import { ApiError } from '@/api/client';
import { AppearanceSetting } from '@/AppearanceSetting';
import type { Device, UserSettings } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { LinkDevice } from '@/auth/LinkDevice';
import { RecoveryCodes } from '@/auth/RecoveryCodes';
import { Button } from '@/components/Button';
import { Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { EmergencyCalls } from '@/emergency/EmergencyCalls';
import { formatDateTime } from '@/format';
import { EmailReading } from '@/google/EmailReading';
import { GoogleSettings } from '@/google/GoogleSettings';
import { OutboundSwitch } from '@/google/OutboundSwitch';
import { PushSettings } from '@/push/PushSettings';
import { SecurityReport } from '@/security/SecurityReport';
import { isValidAssistantName, NAME_CHARACTERS_MESSAGE, plainPunctuation } from '@/settings';
import { AskFirst } from '@/spend/AskFirst';
import { SpendSummary, TimeZoneSetting } from '@/spend/SpendAndZone';
import { useTheme } from '@/theme';
import { useAssistantName } from '@/useAssistantName';
import { VerifierEval } from '@/verifier/VerifierEval';

function messageFor(err: unknown): string {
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
  return err instanceof Error ? err.message : 'Something went wrong.';
}

/** Settings tab: assistant name, kill switch, devices, notifications, sign out (#31). */
export default function SettingsScreen() {
  const t = useTheme();
  const assistantName = useAssistantName();
  const { call, refresh, signOut, addPasskey } = useAuth();
  const [settings, setSettings] = useState<UserSettings | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const [name, setName] = useState('');
  const [newDevice, setNewDevice] = useState('');
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [securityVersion, setSecurityVersion] = useState(0);
  const [evalShown, setEvalShown] = useState(false);

  useEffect(() => {
    let active = true;
    call((api) => api.verifierEvalAvailable())
      .then((r) => active && setEvalShown(r.available))
      .catch(() => active && setEvalShown(false));
    return () => {
      active = false;
    };
  }, [call]);

  const fetchAll = useCallback(
    () => Promise.all([call((api) => api.settings()), call((api) => api.devices())]),
    [call],
  );

  const apply = useCallback(([s, d]: [UserSettings, Device[]]) => {
    setSettings(s);
    setName(s.assistant_name);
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
  }, [fetchAll, apply]);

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

  const trimmed = name.trim();
  const nameValid = isValidAssistantName(trimmed);
  // The server stores curly apostrophes and dashes plain (#528).
  const nameChanged = settings !== null && plainPunctuation(trimmed) !== settings.assistant_name;

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.content}>
        {notice && (
          <Text
            accessibilityRole={notice.error ? 'alert' : 'text'}
            style={{ color: notice.error ? t.danger : t.muted }}
          >
            {notice.text}
          </Text>
        )}

        <Section
          title="Security"
          help="What the Guardian noticed. It only tells you; you decide what to do."
        >
          <SecurityReport version={securityVersion} />
        </Section>

        <Section title="Assistant name">
          <TextInput
            accessibilityLabel="Assistant name"
            value={name}
            maxLength={64}
            onChangeText={setName}
            style={[styles.input, { color: t.text, borderColor: nameValid ? t.border : t.danger }]}
          />
          <Button
            label="Save name"
            disabled={busy || !nameValid || !nameChanged}
            onPress={() =>
              run(async () => {
                setSettings(await call((api) => api.updateSettings(trimmed)));
                await refresh();
                return 'Name saved.';
              })
            }
          />
        </Section>

        <Section
          title="Kill switch"
          help="When on, every agent action is blocked. Turning it off needs a passkey check."
        >
          <View style={styles.row}>
            <Text style={{ color: t.text }}>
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
          title="Model spend"
          help="Model calls stop when a cap is reached. Days and months follow your time zone."
        >
          <SpendSummary />
        </Section>

        <Section
          title="Ask before spending"
          help="Every plan says the most its reply can cost. Above this amount, nothing runs until you tap Go ahead. Raising it needs a passkey check."
        >
          <AskFirst assistantName={assistantName} />
        </Section>

        {evalShown && (
          <Section
            title="Verifier eval (developer, staging only)"
            help="Measures how often each verifier model catches seeded errors in synthetic results. Staging only; needs a passkey check; costs a few dollars of model budget."
          >
            <VerifierEval />
          </Section>
        )}

        <Section title="Appearance" help="Light, dark, or follow this device’s setting. Saved on this device only.">
          <AppearanceSetting />
        </Section>

        <Section
          title="Time zone"
          help="Briefs, nudges and due dates follow it. An IANA name, e.g. America/New_York."
        >
          {settings && (
            <TimeZoneSetting key={settings.time_zone} settings={settings} onSaved={setSettings} />
          )}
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
          <Text style={{ color: t.muted }}>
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
              style={[styles.input, styles.wrapGrow, { color: t.text, borderColor: t.border }]}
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
          title="Gmail"
          help="Reads your inbox: bills, meeting invites, orders and deadlines go on your checklist. Once connected, drafts and the assistant’s calendar can be turned on from the web app. Connecting needs a passkey check; disconnecting deletes everything synced."
        >
          <GoogleSettings />
        </Section>

        <Section
          title="Email"
          help="Promotions and Social mail is kept but never read. Raising the limit needs a passkey check."
        >
          <EmailReading assistantName={assistantName} />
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

        <Section title="Notifications">
          <PushSettings />
        </Section>

        <Section title="Session">
          <Button label="Sign out" disabled={busy} onPress={() => void signOut()} />
        </Section>
      </ScrollView>
    </Screen>
  );
}

function Section({ title, help, children }: { title: string; help?: string; children: ReactNode }) {
  const t = useTheme();
  return (
    <View style={styles.section}>
      <Text accessibilityRole="header" style={[styles.heading, { color: t.text }]}>
        {title}
      </Text>
      {help ? <Text style={{ color: t.muted }}>{help}</Text> : null}
      {children}
    </View>
  );
}

const styles = StyleSheet.create({
  content: { padding: 16, gap: 24 },
  section: { gap: 8 },
  heading: { fontSize: 18, fontWeight: '600' },
  row: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
  grow: { flex: 1 },
  wrap: { flexWrap: 'wrap' },
  wrapGrow: { flexGrow: 1, flexBasis: 200 },
});
