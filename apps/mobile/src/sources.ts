/**
 * Source links (#57) to app routes. The server returns app paths such as
 * `/chat#message-<id>`, `/task/<id>#message-<id>`, `/commitments/<id>` and
 * `/people/<id>#fact-<id>`, `/email/<id>`, `/task/<id>#web-<id>` (a web
 * page the owner approved) and `/calendar#event-<id>`; this maps them onto the
 * screens that exist.
 */
import { appHref } from '@/navigation';

export type Route = { pathname: string; params?: Record<string, string> };

export function routeFor(link: string | null, web?: boolean): Route | null {
  if (!link) return null;
  const path = link.split('#')[0] ?? '';
  const parts = path.split('/').filter(Boolean);
  switch (parts[0]) {
    case 'chat':
      return { pathname: '/chat' };
    case 'task':
      return parts[1] ? { pathname: '/task/[id]', params: { id: parts[1] } } : null;
    case 'tasks':
      return { pathname: '/tasks' };
    case 'commitments':
      return { pathname: '/tasks', params: { show: 'commitments' } };
    case 'people':
      return parts[1] ? { pathname: '/person/[id]', params: { id: parts[1] } } : null;
    case 'email':
      return parts[1] ? { pathname: '/email/[id]', params: { id: parts[1] } } : null;
    case 'approvals':
      return { pathname: appHref('/approvals', web) };
    case 'calendar':
      return { pathname: appHref('/calendar', web) };
    default:
      return null;
  }
}

/** A short label for a source, for buttons and screen readers. */
export function sourceLabel(kind: string | null): string {
  switch (kind) {
    case 'message':
      return 'Your message';
    case 'capture':
      return 'Your capture';
    case 'commitment':
      return 'Commitment';
    case 'fact':
    case 'person':
      return 'Person card';
    case 'task':
      return 'Task';
    case 'event':
      return "Assistant's calendar";
    case 'email':
    case 'email_item':
      return 'Email';
    case 'web':
      return "Web page (the site's words)";
    default:
      return 'Source unavailable';
  }
}
