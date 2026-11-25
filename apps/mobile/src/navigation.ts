import type Ionicons from '@expo/vector-icons/Ionicons';
import type { ComponentProps } from 'react';

type IconName = ComponentProps<typeof Ionicons>['name'];

/** The tabs from the master brief, in order, plus Commitments and People (#59). */
/** `short` is the tab-bar label on phones; `title` is used everywhere else. */
export const TABS: { name: string; title: string; short: string; icon: IconName }[] = [
  { name: 'index', title: 'Chat', short: 'Chat', icon: 'chatbubbles-outline' },
  { name: 'tasks', title: 'Tasks', short: 'Tasks', icon: 'checkbox-outline' },
  { name: 'commitments', title: 'Commitments', short: 'Promises', icon: 'hand-left-outline' },
  { name: 'people', title: 'People', short: 'People', icon: 'people-outline' },
  { name: 'approvals', title: 'Approvals', short: 'Approve', icon: 'shield-checkmark-outline' },
  { name: 'decisions', title: 'Decision Log', short: 'Decisions', icon: 'git-branch-outline' },
  { name: 'activity', title: 'Activity', short: 'Activity', icon: 'pulse-outline' },
  { name: 'calendar', title: 'Calendar', short: 'Calendar', icon: 'calendar-outline' },
  { name: 'settings', title: 'Settings', short: 'Settings', icon: 'settings-outline' },
];
