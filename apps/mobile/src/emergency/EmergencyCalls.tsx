/**
 * Settings → Emergency calls (Phase 8 slice 2, #221; ADR 0038).
 *
 * The owner's own number (step-up to set it), its verification call and
 * code, the standing approval that lets the server phone them when a serious
 * alert goes unanswered, a test call (step-up, one an hour) and the recent
 * calls. Every call needs the owner's passkey approval and is placed by the
 * executor; this screen only proposes and approves. The number is never
 * shown in full: the server sends its last two digits only.
 */
import { useCallback, useEffect, useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";

import { ApiError } from "@/api/client";
import type { EmergencyCallRecord, EmergencyState } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/Button";
import { Card, CardMeta } from "@/components/Card";
import { formatDateTime } from "@/format";
import { useRefreshOnFocus } from "@/refresh/useRefreshOnFocus";
import { useTheme } from "@/theme";

const E164 = /^\+[1-9]\d{6,14}$/; // as the server's E164
const CODE = /^\d{6}$/;

const ERRORS: Record<string, string> = {
  bad_number:
    "Use the international format: a plus sign, the country code and the number (e.g. +15551234567).",
  no_number: "Add your number first.",
  not_verified: "Verify your number first.",
  no_code:
    "There is no code to check: approve the verification call first, or ask for a new one.",
  wrong_code:
    "That code isn't right. After five wrong tries, ask for a new call.",
  too_soon: "One test call an hour. Try again later.",
  step_up_required:
    "Your passkey check expired. Confirm it's you again, then retry.",
  expired: "That request expired. Ask for it again.",
};

/** A proposal was made but the passkey approval didn't happen: say where it
 * waits instead of "nothing was changed". */
async function approveOrWait(
  approve: () => Promise<unknown>,
  waiting: string,
): Promise<void> {
  try {
    await approve();
  } catch (err) {
    const why =
      err instanceof Error && err.name === "NotAllowedError"
        ? "The passkey prompt was cancelled."
        : emergencyError(err);
    throw new Error(`${why} ${waiting}`);
  }
}

/** Plain words for an API error or a cancelled passkey prompt. */
export function emergencyError(err: unknown): string {
  if (err instanceof ApiError) {
    return (
      ERRORS[err.detail] ?? `The server returned an error (${err.status}).`
    );
  }
  if (err instanceof Error && err.name === "NotAllowedError") {
    return "The passkey prompt was cancelled or timed out. Nothing was changed.";
  }
  return err instanceof Error ? err.message : "Something went wrong.";
}

const REASONS: Record<string, string> = {
  outbound_stopped: '"Stop all outbound" was on',
  cap_per_day: "the daily limit was reached",
  cap_gap: "another call was placed minutes before",
  acknowledged: "you had already seen the alert",
  not_approved: "emergency calls were turned off",
  not_run: "the server could not run it in time",
  interrupted: "it was interrupted",
};

/** One call as a line: time, then outcome. Never the number. */
export function callLine(c: EmergencyCallRecord): string {
  const when = formatDateTime(c.created_at);
  if (c.status === "placed") return `${when}: call placed.`;
  if (c.status === "queued" || c.status === "calling")
    return `${when}: calling…`;
  const why = (c.reason && REASONS[c.reason]) ?? "a check failed";
  return c.status === "refused"
    ? `${when}: not placed (${why}).`
    : `${when}: failed (${why}).`;
}

export function EmergencyCalls() {
  const t = useTheme();
  const { call, approve } = useAuth();
  const [state, setState] = useState<EmergencyState | null>(null);
  const [number, setNumber] = useState("");
  const [code, setCode] = useState("");
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      call((api) => api.emergency())
        .then(setState)
        .catch((err: unknown) =>
          setNotice({ text: emergencyError(err), error: true }),
        ),
    [call],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setNotice(null);
    try {
      setNotice({ text: await action(), error: false });
    } catch (err) {
      setNotice({ text: emergencyError(err), error: true });
    } finally {
      setBusy(false);
      await load();
    }
  }

  if (!state) {
    return notice ? (
      <Text accessibilityRole="alert" style={{ color: t.danger }}>
        {notice.text}
      </Text>
    ) : (
      <Text style={{ color: t.muted }}>Loading…</Text>
    );
  }

  const ending = state.number_ending
    ? `+•• •••• ••${state.number_ending}`
    : null;
  const testWait =
    state.test_available_at && new Date(state.test_available_at) > new Date()
      ? state.test_available_at
      : null;
  const trimmed = number.trim();

  if (!state.calls_enabled) {
    return (
      <View style={styles.box}>
        <Text style={{ color: t.text }}>Phone calls: off.</Text>
        <Text style={{ color: t.muted }}>
          Emergency alerts reach you as notifications instead, repeated (5, 15
          and 30 minutes, then every hour) until you mark the alert as seen.
          Phone calls are built and can be turned on on request: they need a
          Twilio account (docs/emergency-calls.md).
        </Text>
        <FocusNote />
      </View>
    );
  }

  return (
    <View style={styles.box}>
      {!state.provider_configured && (
        <Text accessibilityRole="alert" style={{ color: t.danger }}>
          No phone provider is set up on this server, so no call can be placed
          yet. The set-up is in docs/emergency-calls.md.
        </Text>
      )}
      <Text style={{ color: t.muted }}>
        Calls come only from this server, so only while it is on and awake. A
        call says only that there is an urgent security alert; it never reads
        out details.
      </Text>
      <FocusNote />

      <Text style={{ color: t.text }}>
        {ending
          ? `Your number: ${ending} (${state.number_verified ? "verified" : "not verified yet"})`
          : "No number yet."}
      </Text>
      <View style={styles.row}>
        <TextInput
          accessibilityLabel="Your phone number, international format"
          placeholder="+15551234567"
          placeholderTextColor={t.muted}
          value={number}
          maxLength={16}
          keyboardType="phone-pad"
          autoComplete="tel"
          onChangeText={setNumber}
          style={[
            styles.input,
            styles.grow,
            { color: t.text, borderColor: t.border },
          ]}
        />
        <Button
          label={state.number_set ? "Replace number" : "Save number"}
          disabled={busy || !E164.test(trimmed)}
          onPress={() =>
            run(async () => {
              await call((api) => api.setEmergencyNumber(trimmed));
              setNumber("");
              return "Number saved. Approve the verification call below: it speaks a six-digit code.";
            })
          }
        />
      </View>

      {state.verify_approval_id && (
        <Button
          label="Approve the verification call"
          disabled={busy || !state.provider_configured}
          onPress={() =>
            run(async () => {
              await approve(state.verify_approval_id as string);
              return "Approved. Your phone will ring shortly; type the code it says below.";
            })
          }
        />
      )}

      {state.number_set &&
        !state.number_verified &&
        !state.verify_approval_id && (
          <View style={styles.row}>
            <TextInput
              accessibilityLabel="The six-digit code from the call"
              placeholder="123456"
              placeholderTextColor={t.muted}
              value={code}
              maxLength={6}
              keyboardType="number-pad"
              autoComplete="one-time-code"
              onChangeText={setCode}
              style={[
                styles.input,
                styles.grow,
                { color: t.text, borderColor: t.border },
              ]}
            />
            <Button
              label="Verify"
              disabled={busy || !CODE.test(code)}
              onPress={() =>
                run(async () => {
                  await call((api) => api.verifyEmergencyNumber(code));
                  setCode("");
                  return "Number verified.";
                })
              }
            />
          </View>
        )}

      {state.number_verified && (
        <>
          <Text style={{ color: t.text }}>
            {state.standing_status === "approved"
              ? "Emergency calls: on. If a serious security alert stays unanswered, the server calls you (the wait and limits are in the approval you signed)."
              : state.standing_status === "pending"
                ? "Emergency calls: waiting for your passkey approval."
                : "Emergency calls: off."}
          </Text>
          {state.standing_status === null && (
            <Button
              label="Turn on emergency calls"
              disabled={busy}
              onPress={() =>
                run(async () => {
                  const { approval_id } = await call((api) =>
                    api.proposeStandingCall(),
                  );
                  await approveOrWait(
                    () => approve(approval_id),
                    'Emergency calls wait for your approval: use "Approve emergency calls" below.',
                  );
                  return "Emergency calls are on.";
                })
              }
            />
          )}
          {state.standing_status === "pending" &&
            state.standing_approval_id && (
              <Button
                label="Approve emergency calls"
                disabled={busy}
                onPress={() =>
                  run(async () => {
                    await approve(state.standing_approval_id as string);
                    return "Emergency calls are on.";
                  })
                }
              />
            )}
          {state.standing_status !== null && (
            <Button
              label="Turn off emergency calls"
              tone="danger"
              disabled={busy}
              onPress={() =>
                run(async () => {
                  await call((api) => api.withdrawStandingCall());
                  return "Emergency calls are off.";
                })
              }
            />
          )}
          {state.test_approval_id ? (
            <Button
              label="Approve the test call"
              disabled={busy || !state.provider_configured}
              onPress={() =>
                run(async () => {
                  await approve(state.test_approval_id as string);
                  return "Approved. Your phone will ring shortly with a test message.";
                })
              }
            />
          ) : (
            <Button
              label="Test call"
              disabled={busy || testWait !== null || !state.provider_configured}
              onPress={() =>
                run(async () => {
                  const { approval_id } = await call((api) =>
                    api.proposeTestCall(),
                  );
                  await approveOrWait(
                    () => approve(approval_id),
                    'The test call waits 15 minutes for your approval: use "Approve the test call" below.',
                  );
                  return "Approved. Your phone will ring shortly with a test message.";
                })
              }
            />
          )}
          <Text style={{ color: t.muted }}>
            {testWait
              ? `Next test call possible after ${formatDateTime(testWait)}.`
              : "One test call an hour; it needs a passkey check."}
          </Text>
        </>
      )}

      {state.calls.length > 0 && (
        <Card>
          {state.calls.slice(0, 5).map((c, i) => (
            <CardMeta key={`${c.created_at}-${i}`}>{callLine(c)}</CardMeta>
          ))}
        </Card>
      )}

      {notice && (
        <Text
          accessibilityRole={notice.error ? "alert" : "text"}
          style={{ color: notice.error ? t.danger : t.muted }}
        >
          {notice.text}
        </Text>
      )}
    </View>
  );
}

/** iPhone Focus modes silence notifications unless the app is allowed. */
export function FocusNote() {
  const t = useTheme();
  return (
    <Text style={{ color: t.muted }}>
      On iPhone, a Focus (Do Not Disturb, Sleep, Work…) can hold these alerts
      back. To let them through: Settings › Focus › each mode you use › Apps ›
      Add, then choose this app (installed from the Home Screen). Apple&apos;s
      documentation for Home Screen web apps offers no &quot;Time
      Sensitive&quot; notifications (that is for App Store apps), so allowing
      the app in each Focus is the way to be sure.
    </Text>
  );
}

const styles = StyleSheet.create({
  box: { gap: 8 },
  row: { flexDirection: "row", alignItems: "center", gap: 8 },
  input: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
  },
  grow: { flex: 1 },
});
