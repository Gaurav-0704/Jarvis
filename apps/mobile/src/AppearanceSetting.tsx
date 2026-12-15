import { SegmentTabs } from '@/components/SegmentTabs';
import { useAppearance } from '@/theme';
import type { Appearance } from '@/theme';

const OPTIONS: readonly { label: string; value: Appearance }[] = [
  { label: 'System', value: 'system' },
  { label: 'Light', value: 'light' },
  { label: 'Dark', value: 'dark' },
];

/** Light / Dark / System for this device (Phase 12, D6). Saved on the device only. */
export function AppearanceSetting() {
  const { appearance, setAppearance } = useAppearance();
  return <SegmentTabs label="Appearance" options={OPTIONS} value={appearance} onChange={setAppearance} />;
}
