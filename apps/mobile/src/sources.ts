/**
 * Source links (#57) to app routes. The server returns app paths such as
 * `/chat#message-<id>`, `/task/<id>#message-<id>`, `/commitments/<id>` and
 * `/people/<id>#fact-<id>` and `/email/<id>`; this maps them onto the
 * screens that exist.
 */
export type Route = { pathname: string; params?: Record<string, string> };

export function routeFor(link: string | null): Route | null {
  if (!link) return null;
  const path = link.split('#')[0] ?? '';
  const parts = path.split('/').filter(Boolean);
  switch (parts[0]) {
    case 'chat':
      return { pathname: '/' };
    case 'task':
      return parts[1] ? { pathname: '/task/[id]', params: { id: parts[1] } } : null;
    case 'tasks':
      return { pathname: '/tasks' };
    case 'commitments':
      return { pathname: '/commitments' };
    case 'people':
      return parts[1] ? { pathname: '/person/[id]', params: { id: parts[1] } } : null;
    case 'email':
      return parts[1] ? { pathname: '/email/[id]', params: { id: parts[1] } } : null;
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
      return 'Person card';
    case 'email':
    case 'email_item':
      return 'Email';
    default:
      return 'Source unavailable';
  }
}
