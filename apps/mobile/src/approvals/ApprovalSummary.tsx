/**
 * One approval in the Approvals list: a summary only (Phase 12 D10). There
 * is no Approve here, and no swipe, long-press or batch approve (D5): the
 * row opens the full card, where Approve comes after the whole diff.
 */
import { StyleSheet, Text, View } from 'react-native';

import type { Approval } from '@/api/client';
import { RISK_TONE } from '@/approvals/ApprovalCard';
import { expiryText, riskText, verifierHead, verifierText, verifierTone } from '@/approvals/diff';
import { Badge, Card } from '@/components/Card';
import { useTheme } from '@/theme';
import { space, type } from '@/themeTokens';

/** What a screen reader hears for the row: everything it shows. */
export function summaryLabel(a: Approval): string {
  const state = a.status === 'pending' ? 'waiting for you' : a.status;
  return `Open approval: ${a.summary}. ${riskText(a.risk)}. ${verifierText(a.verification)}. ${state}.`;
}

export function ApprovalSummary({ approval: a, onOpen }: { approval: Approval; onOpen: () => void }) {
  const t = useTheme();
  return (
    <Card onPress={onOpen} accessibilityLabel={summaryLabel(a)} accessibilityHint="Opens the full request">
      <View style={styles.row}>
        <Badge label={riskText(a.risk)} tone={RISK_TONE[a.risk]} />
        <Badge label={verifierHead(a.verification)} tone={verifierTone(a.verification)} />
        {a.status !== 'pending' && <Badge label={a.status} />}
      </View>
      <Text style={[type.headline, { color: t.text }]}>{a.summary}</Text>
      {a.status === 'pending' && <Text style={[type.caption, { color: t.muted }]}>{expiryText(a)}</Text>}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: space.sm, flexWrap: 'wrap' },
});
