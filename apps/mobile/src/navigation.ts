import { Platform } from 'react-native';

import { appBasePath } from '@/config';
import type { IconName } from '@/tabIconPaths';

export interface Tab {
  name: string;
  title: string;
  /** The tab-bar label on phones; ``title`` is used everywhere else. */
  short: string;
  icon: IconName;
  /** In the phone tab bar; the rest are under More (#74). */
  phone: boolean;
}

/** The tabs from the master brief, plus Commitments and People (#59) and the
 * Inbox (#391). The
 * phone bar is Chat, Tasks, Approvals and Commitments; People is under More
 * (owner decision, #390). */
export const TABS: Tab[] = [
  { name: 'index', title: 'Chat', short: 'Chat', icon: 'chatbubbles-outline', phone: true },
  { name: 'tasks', title: 'Tasks', short: 'Tasks', icon: 'checkbox-outline', phone: true },
  {
    name: 'approvals',
    title: 'Approvals',
    short: 'Approvals',
    icon: 'shield-checkmark-outline',
    phone: true,
  },
  {
    name: 'commitments',
    title: 'Commitments',
    short: 'Commitments',
    icon: 'hand-left-outline',
    phone: true,
  },
  { name: 'people', title: 'People', short: 'People', icon: 'people-outline', phone: false },
  { name: 'inbox', title: 'Inbox', short: 'Inbox', icon: 'mail-outline', phone: false },
  {
    name: 'decisions',
    title: 'Decision Log',
    short: 'Decisions',
    icon: 'git-branch-outline',
    phone: false,
  },
  { name: 'drafts', title: 'Drafts', short: 'Drafts', icon: 'create-outline', phone: false },
  {
    name: 'engineering',
    title: 'Engineering',
    short: 'Engineering',
    icon: 'construct-outline',
    phone: false,
  },
  {
    name: 'assistants',
    title: 'Other assistants',
    short: 'Assistants',
    icon: 'git-network-outline',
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

/**
 * The in-app link to a tab. On the web the app is served under a base path
 * (`/app`), and expo-router strips that prefix from in-app paths with no word
 * boundary, so `/approvals` became `rovals` ("Unmatched route", #81). Giving
 * the base path explicitly means only it is stripped.
 */
export function tabHref(name: string, web: boolean = Platform.OS === 'web'): string {
  return appHref(`/${name}`, web);
}

/**
 * Any in-app path (`/approvals`, `/task/[id]`), safe under the web base
 * path: every pushed path goes through this, so a route that starts with
 * the base path's letters ("approvals" and "/app") is never cut (#363).
 */
export function appHref(path: string, web: boolean = Platform.OS === 'web'): string {
  return `${web ? appBasePath() : ''}${path}`;
}

