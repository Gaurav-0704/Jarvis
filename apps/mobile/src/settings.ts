/**
 * Client-side mirror of the core's assistant-name rule (settings_routes.py).
 * The core is authoritative; this only gives instant feedback.
 */
const NAME_RULE = /^[\p{L}\p{N}](?:[\p{L}\p{N}_ .'-]*[\p{L}\p{N}])?$/u;

export function isValidAssistantName(name: string): boolean {
  return name.length >= 1 && name.length <= 64 && NAME_RULE.test(name);
}
