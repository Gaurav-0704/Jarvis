import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Approval } from '@/api/client';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { formatDateTime } from '@/format';
import { useTheme } from '@/theme';

const RISK_TONE = { low: 'ok', medium: 'warn', high: 'danger' } as const;

/** Why the buttons are disabled: approvals can't execute until Phase 3. */
export const NOT_YET =
  "Approving isn't switched on yet. Nothing can run until the secure executor is in place.";

export function ApprovalCard({ approval: a }: { approval: Approval }) {
  const t = useTheme();
  const pending = a.status === 'pending';
  return (
    <Card accessibilityLabel={`Approval: ${a.summary}`}>
      <View style={styles.row}>
        <Badge label={`${a.risk} risk`} tone={RISK_TONE[a.risk]} />
        <Badge label={a.status} />
      </View>
      <CardTitle>{a.summary}</CardTitle>
      <CardMeta>Action: {a.action}</CardMeta>
      <CardMeta>Target: {a.target}</CardMeta>
      <CardMeta>
        Requested {formatDateTime(a.created_at)}
        {a.expires_at ? ` · expires ${formatDateTime(a.expires_at)}` : ''}
      </CardMeta>
      {pending && (
        <>
          <View style={styles.row}>
            {['Approve', 'Reject'].map((label) => (
              <Pressable
                key={label}
                accessibilityRole="button"
                accessibilityLabel={label}
                accessibilityHint={NOT_YET}
                disabled
                style={[styles.button, { borderColor: t.border }]}
              >
                <Text style={{ color: t.muted }}>{label}</Text>
              </Pressable>
            ))}
          </View>
          <Text style={{ color: t.muted, fontSize: 12 }}>{NOT_YET}</Text>
        </>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
  button: { borderWidth: 1, borderRadius: 8, paddingHorizontal: 14, paddingVertical: 8, opacity: 0.6 },
});
