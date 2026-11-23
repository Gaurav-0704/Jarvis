/**
 * Exact mirror of the core's assistant-name rule (settings_routes.py,
 * ASSISTANT_NAME_PATTERN). The core is authoritative; this only gives
 * instant feedback. Letters, digits and combining marks (needed by scripts
 * such as Devanagari) plus space . ' -; no joiners or other invisibles.
 */
const NAME_RULE = /^[\p{L}\p{N}](?:[\p{L}\p{M}\p{N} .'-]*[\p{L}\p{M}\p{N}])?$/u;

export function isValidAssistantName(name: string): boolean {
  const length = [...name].length; // code points, as the server counts
  return length >= 1 && length <= 64 && NAME_RULE.test(name);
}
