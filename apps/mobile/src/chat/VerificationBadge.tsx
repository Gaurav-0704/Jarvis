import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { SourceLink, Verification } from '@/api/client';
import { Badge } from '@/components/Card';
import { routeFor, sourceLabel } from '@/sources';
import { useTheme } from '@/theme';

/** The label shown on a checked result (#56). */
export function verificationLabel(v: Verification): string {
  if (!v.passed) return 'Not verified';
  const levels = v.levels.map((l) => l.level).join(', ');
  return `Verified (${levels}), ${v.confidence} confidence`;
}

/**
 * Verification badge and the sources each line cites (#56, #57). Sources
 * expand on press; each opens where it came from, or says it's unavailable.
 */
export function VerificationBadge({ verification }: { verification: Verification }) {
  const t = useTheme();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const sources = uniqueSources(verification);
  const tone = !verification.passed ? 'danger' : verification.confidence === 'low' ? 'warn' : 'ok';

  return (
    <View style={styles.box}>
      <Badge label={verificationLabel(verification)} tone={tone} />
      {sources.length > 0 && (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={`${open ? 'Hide' : 'Show'} sources (${sources.length})`}
          onPress={() => setOpen((o) => !o)}
        >
          <Text style={{ color: t.primary, fontSize: 13 }}>
            {open ? 'Hide sources' : `Sources (${sources.length})`}
          </Text>
        </Pressable>
      )}
      {open &&
        sources.map((s) => {
          const route = routeFor(s.link);
          const label = sourceLabel(s.kind);
          return route ? (
            <Pressable
              key={s.ref}
              accessibilityRole="link"
              accessibilityLabel={`Open source: ${label}`}
              onPress={() => router.push(route as never)}
            >
              <Text style={{ color: t.primary, fontSize: 13 }}>{label}</Text>
            </Pressable>
          ) : (
            <Text key={s.ref} style={{ color: t.muted, fontSize: 13 }}>
              {label}
            </Text>
          );
        })}
    </View>
  );
}

function uniqueSources(v: Verification): SourceLink[] {
  const seen = new Map<string, SourceLink>();
  for (const claim of v.claims) for (const s of claim.sources) seen.set(s.ref, s);
  return [...seen.values()];
}

const styles = StyleSheet.create({
  box: { gap: 4, marginTop: 6 },
});
