import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { SourceLink, Verification } from '@/api/client';
import { Badge } from '@/components/Card';
import { ListRow } from '@/components/ListRow';
import { Sheet } from '@/components/Sheet';
import { routeFor, sourceLabel } from '@/sources';
import { useTheme } from '@/theme';
import { MIN_TARGET, radius, space, type } from '@/themeTokens';

/** The label shown on a checked result (#56). */
export function verificationLabel(v: Verification): string {
  if (!v.passed) return 'Not verified';
  const levels = v.levels.map((l) => l.level).join(', ');
  return `Verified (${levels}), ${v.confidence} confidence`;
}

/**
 * The verification chip and the sources each line cites (#56, #57; Phase
 * 12 slice 4). The chip says the result in words; "Sources" opens a sheet
 * where each source opens where it came from, or says it's unavailable.
 */
export function VerificationBadge({ verification }: { verification: Verification }) {
  const tone = !verification.passed ? 'danger' : verification.confidence === 'low' ? 'warn' : 'ok';
  return (
    <View style={styles.box}>
      <Badge label={verificationLabel(verification)} tone={tone} />
      <VerificationSources verification={verification} />
    </View>
  );
}

/** "Sources (n)", which opens a sheet of the sources the result cites; also
 * used on the approval card (Phase 12 D4). Nothing when there are none. */
export function VerificationSources({ verification }: { verification: Verification }) {
  const t = useTheme();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const sources = uniqueSources(verification);
  if (sources.length === 0) return null;

  return (
    <>
      {sources.length > 0 && (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={`Show sources (${sources.length})`}
          onPress={() => setOpen(true)}
          style={[styles.sources, { borderColor: t.controlBorder }]}
        >
          <Text
            style={[type.caption, { color: t.primary, fontWeight: '600' }]}
          >{`Sources (${sources.length})`}</Text>
        </Pressable>
      )}
      <Sheet visible={open} title={`Sources (${sources.length})`} onClose={() => setOpen(false)}>
        <Text style={[type.callout, { color: t.muted }]}>{verificationLabel(verification)}</Text>
        <View style={[styles.list, { borderColor: t.border }]}>
          {sources.map((s, i) => {
            const route = routeFor(s.link);
            const label = sourceLabel(s.kind);
            const last = i === sources.length - 1;
            return route ? (
              <ListRow
                key={s.ref}
                title={label}
                accessibilityLabel={`Open source: ${label}`}
                onPress={() => {
                  setOpen(false);
                  router.push(route as never);
                }}
                last={last}
              />
            ) : (
              <ListRow key={s.ref} title={label} subtitle="Not available to open" last={last} />
            );
          })}
        </View>
      </Sheet>
    </>
  );
}

function uniqueSources(v: Verification): SourceLink[] {
  const seen = new Map<string, SourceLink>();
  for (const claim of v.claims) for (const s of claim.sources) seen.set(s.ref, s);
  return [...seen.values()];
}

const styles = StyleSheet.create({
  box: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: space.sm,
    marginTop: space.xs,
  },
  sources: {
    minHeight: MIN_TARGET,
    justifyContent: 'center',
    paddingHorizontal: space.md,
    borderWidth: 1,
    borderRadius: radius.pill,
  },
  list: { borderWidth: 1, borderRadius: radius.control, overflow: 'hidden' },
});
