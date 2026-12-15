import { Platform } from 'react-native';

import { appBasePath } from '@/config';
import type { IconName } from '@/tabIconPaths';

/** Where a tab sits (Phase 12 D3): the phone bar, a group under More, or
 * nowhere (a route kept for links, such as Commitments, now a Tasks segment). */
export type TabGroup = 'bar' | 'work' | 'records' | 'connections' | 'settings' | 'hidden';

export interface Tab {
  name: string;
  title: string;
  /** The tab-bar label on phones; ``title`` is used everywhere else. */
  short: string;
  icon: IconName;
  group: TabGroup;
}

/** Every tab, in rail order. The phone bar is Today, Chat, Approvals and
 * Tasks, then More (Phase 12 D3, replacing #390's bar). Today opens the app
 * (D2). Commitments is a Tasks segment (slice 4); its route stays for links. */
export const TABS: Tab[] = [
  { name: 'index', title: 'Today', short: 'Today', icon: 'sunny-outline', group: 'bar' },
  { name: 'chat', title: 'Chat', short: 'Chat', icon: 'chatbubbles-outline', group: 'bar' },
  {
    name: 'approvals',
    title: 'Approvals',
    short: 'Approvals',
    icon: 'shield-checkmark-outline',
    group: 'bar',
  },
  { name: 'tasks', title: 'Tasks', short: 'Tasks', icon: 'checkbox-outline', group: 'bar' },
  { name: 'inbox', title: 'Inbox', short: 'Inbox', icon: 'mail-outline', group: 'work' },
  { name: 'calendar', title: 'Calendar', short: 'Calendar', icon: 'calendar-outline', group: 'work' },
  { name: 'people', title: 'People', short: 'People', icon: 'people-outline', group: 'work' },
  { name: 'drafts', title: 'Drafts', short: 'Drafts', icon: 'create-outline', group: 'work' },
  {
    name: 'engineering',
    title: 'Engineering',
    short: 'Engineering',
    icon: 'construct-outline',
    group: 'work',
  },
  {
    name: 'decisions',
    title: 'Decision Log',
    short: 'Decisions',
    icon: 'git-branch-outline',
    group: 'records',
  },
  { name: 'activity', title: 'Activity', short: 'Activity', icon: 'pulse-outline', group: 'records' },
  {
    name: 'assistants',
    title: 'Other assistants',
    short: 'Assistants',
    icon: 'git-network-outline',
    group: 'connections',
  },
  { name: 'settings', title: 'Settings', short: 'Settings', icon: 'settings-outline', group: 'settings' },
  {
    name: 'commitments',
    title: 'Commitments',
    short: 'Commitments',
    icon: 'hand-left-outline',
    group: 'hidden',
  },
];

/** The fifth phone tab: the tabs that don't fit, in groups (#74, Phase 12). */
export const MORE: Tab = {
  name: 'more',
  title: 'More',
  short: 'More',
  icon: 'ellipsis-horizontal-circle-outline',
  group: 'bar',
};

/** More's sections, in order (Phase 12, "Shared" item 2). */
export const MORE_GROUPS: { title: string; tabs: Tab[] }[] = (
  [
    ['Work', 'work'],
    ['Records', 'records'],
    ['Connections', 'connections'],
    ['Settings', 'settings'],
  ] as const
).map(([title, group]) => ({ title, tabs: TABS.filter((t) => t.group === group) }));

/** Tabs reached from More on phones. */
export const MORE_TABS = MORE_GROUPS.flatMap((g) => g.tabs);

/** Whether ``tab`` is in the tab bar: on wide screens every tab but More and
 * the hidden ones; on phones the bar tabs and More. The others stay routable. */
export function inBar(tab: Tab, wide: boolean): boolean {
  if (tab.group === 'hidden') return false;
  return wide ? tab !== MORE : tab.group === 'bar';
}

/**
 * A link to the Commitments segment of Tasks, on a filter. `at` makes each
 * link a new navigation, so following it again (after switching segments)
 * still opens it (#633 review).
 */
export function commitmentsLink(status: 'suggested' | 'open'): {
  pathname: '/tasks';
  params: { show: 'commitments'; status: string; at: string };
} {
  return { pathname: '/tasks', params: { show: 'commitments', status, at: String(Date.now()) } };
}

/** Where a screen's Back goes on phones when it has no history: a More
 * screen returns to More (#623), a hidden one to Tasks, a bar tab nowhere. */
export function backTo(name: string): string | null {
  const tab = TABS.find((t) => t.name === name);
  if (!tab || tab.group === 'bar') return null;
  return tab.group === 'hidden' ? 'tasks' : 'more';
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
