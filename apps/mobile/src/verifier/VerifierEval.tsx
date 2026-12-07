import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { EvalRate, EvalRun, EvalTier } from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useRefreshOnFocus } from '@/refresh/useRefreshOnFocus';
import { useTheme } from '@/theme';
import { errorText } from '@/usePaged';

const REFUSED: Record<string, string> = {
  staging_only: 'The verifier eval runs on staging only.',
  developer_only: 'The verifier eval needs developer tools on (JARVIS_DEVELOPER_TOOLS).',
  over_budget: 'Not enough model budget left today for the worst case of a run.',
  already_running: 'A run is already going.',
  no_model: 'No model is connected.',
};

const ERROR_NAMES: Record<string, string> = {
  wrong_date: 'Wrong date',
  unsupported: 'Unsupported claim',
  missing_source: 'Missing source',
  wrong_source: 'Wrong source',
  scope_creep: 'Scope creep',
};

const pct = (v: number) => `${Math.round(v * 100)}%`;

/** "18/20 (90%, 95% CI 70–97%)", or "none" with no trials. */
export function rateLine(r: EvalRate): string {
  if (r.n === 0 || r.rate === null || !r.ci95) return 'none';
  const lo = Math.round(r.ci95[0] * 100);
  return `${r.hits}/${r.n} (${pct(r.rate)}, 95% CI ${lo}–${pct(r.ci95[1])})`;
}

function Tier({ name, tier }: { name: string; tier: EvalTier }) {
  const t = useTheme();
  return (
    <View style={styles.tier}>
      <Text style={[styles.tierTitle, { color: t.text }]}>
        {name} ({tier.model})
      </Text>
      <Text style={{ color: t.text }}>Caught: {rateLine(tier.catch)}</Text>
      <Text style={{ color: t.text }}>False alarms: {rateLine(tier.false_alarm)}</Text>
      {Object.entries(tier.catch_by_error).map(([error, r]) => (
        <Text key={error} style={{ color: t.muted, fontSize: 13 }}>
          {ERROR_NAMES[error] ?? error}: {rateLine(r)}
        </Text>
      ))}
      <Text style={{ color: t.muted, fontSize: 13 }}>
        Cost ${Number(tier.cost_usd).toFixed(2)} (${Number(tier.cost_per_result_usd).toFixed(3)} per
        result){tier.failed_calls.length ? `, ${tier.failed_calls.length} failed calls` : ''}
      </Text>
    </View>
  );
}

/** The verifier eval (#62): run it (staging only, passkey check) and see the latest report. */
export function VerifierEval() {
  const t = useTheme();
  const { call } = useAuth();
  const [run, setRun] = useState<EvalRun | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      call((api) => api.latestVerifierEval())
        .then((r) => {
          setRun(r);
          setLoadError(null);
        })
        .catch((err: unknown) => setLoadError(errorText(err))),
    [call],
  );

  useEffect(() => {
    void load();
  }, [load]);
  useRefreshOnFocus(load);

  async function start() {
    try {
      setRun(await call((api) => api.startVerifierEval()));
      setMessage('Started. It takes a few minutes; refresh to see the report.');
    } catch (err) {
      setMessage(err instanceof ApiError && REFUSED[err.detail] ? REFUSED[err.detail]! : errorText(err));
    }
  }

  const busy = run?.status === 'queued' || run?.status === 'running';
  return (
    <View style={styles.box}>
      {message && (
        <Text accessibilityRole="alert" style={{ color: t.muted }}>
          {message}
        </Text>
      )}
      {loadError && <Text style={{ color: t.muted }}>{loadError}</Text>}
      {run ? (
        <Text style={{ color: t.text }}>
          Latest run: {run.status}
          {run.failure ? ` (${run.failure})` : ''}. Worst case ${Number(run.estimate_usd).toFixed(2)}
          {run.cost_usd ? `, spent $${Number(run.cost_usd).toFixed(2)}` : ''}.
        </Text>
      ) : (
        <Text style={{ color: t.muted }}>No run yet.</Text>
      )}
      {run?.report && (
        <>
          <Tier name="Routine verifier" tier={run.report.tiers.routine} />
          <Tier name="High-stakes verifier" tier={run.report.tiers.high} />
        </>
      )}
      <View style={styles.row}>
        <Button label="Run verifier eval" disabled={busy} onPress={() => void start()} />
        <Button label="Refresh" onPress={() => void load()} />
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6 },
  tier: { gap: 2, marginTop: 6 },
  tierTitle: { fontWeight: '700' },
  row: { flexDirection: 'row', gap: 8, marginTop: 4, flexWrap: 'wrap' },
});
