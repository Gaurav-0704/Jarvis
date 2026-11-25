import type Ionicons from '@expo/vector-icons/Ionicons';
import type { ComponentProps } from 'react';

type IconName = ComponentProps<typeof Ionicons>['name'];

export interface Tab {
  name: string;
  title: string;
  /** The tab-bar label on phones; ``title`` is used everywhere else. */
  short: string;
  icon: IconName;
  /** In the phone tab bar; the rest are under More (#74). */
  phone: boolean;
}

/** The tabs from the master brief, in order, plus Commitments and People (#59). */
export const TABS: Tab[] = [
  { name: 'index', title: 'Chat', short: 'Chat', icon: 'chatbubbles-outline', phone: true },
  { name: 'tasks', title: 'Tasks', short: 'Tasks', icon: 'checkbox-outline', phone: true },
  {
    name: 'commitments',
    title: 'Commitments',
    short: 'Commitments',
    icon: 'hand-left-outline',
    phone: true,
  },
  { name: 'people', title: 'People', short: 'People', icon: 'people-outline', phone: true },
  {
    name: 'approvals',
    title: 'Approvals',
    short: 'Approve',
    icon: 'shield-checkmark-outline',
    phone: false,
  },
  {
    name: 'decisions',
    title: 'Decision Log',
    short: 'Decisions',
    icon: 'git-branch-outline',
    phone: false,
  },
  { name: 'activity', title: 'Activity', short: 'Activity', icon: 'pulse-outline', phone: false },
  { name: 'calendar', title: 'Calendar', short: 'Calendar', icon: 'calendar-outline', phone: false },
  { name: 'settings', title: 'Settings', short: 'Settings', icon: 'settings-outline', phone: false },
];

/** The fifth phone tab: a list of the tabs that don't fit (#74). */
export const MORE: Tab = {
  name: 'more',
  title: 'More',
  short: 'More',
  icon: 'ellipsis-horizontal-circle-outline',
  phone: true,
};

/** Tabs reached from More on phones. */
export const MORE_TABS = TABS.filter((t) => !t.phone);

/** Whether ``tab`` is in the tab bar: every tab but More on wide screens; on
 * phones the phone tabs and More. The others stay routable. */
export function inBar(tab: Tab, wide: boolean): boolean {
  return wide ? tab !== MORE : tab.phone;
}
