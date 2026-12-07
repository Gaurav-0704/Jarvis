/**
 * A readable name for an audit-log actor (#374). The log stores ids such as
 * `user:<uuid>` or `agent:life_admin`; the Activity view shows "You", the
 * assistant's name or the department, and the raw id only on tap.
 */

/** Agents with a fixed role name. The router is the assistant itself. */
const ROLES: Record<string, string> = {
  personal_ceo: 'Personal CEO',
  business_ceo: 'Business CEO',
  board: 'Board',
  verifier: 'Verification desk',
};

/** `life_admin` → `Life admin`. */
function words(id: string): string {
  const s = id.replace(/[._-]+/g, ' ').trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function actorName(actor: string, me: { user_id: string; assistant_name: string }): string {
  const i = actor.indexOf(':');
  const kind = i < 0 ? actor : actor.slice(0, i);
  const rest = i < 0 ? '' : actor.slice(i + 1);
  switch (kind) {
    case 'user':
      return rest === me.user_id ? 'You' : 'Another user';
    case 'agent':
      if (rest === 'router') return me.assistant_name;
      return ROLES[rest] ?? (rest ? words(rest) : 'An agent');
    case 'system':
      return rest ? `System: ${words(rest)}` : 'System';
    case 'executor':
      return 'Executor';
    case 'peer':
    case 'peer_message':
      return 'Another assistant';
    case 'device':
      return 'A device';
    default:
      return actor;
  }
}
