/**
 * Build-time app configuration.
 *
 * `EXPO_PUBLIC_*` values are inlined into the client bundle, so they must
 * never hold secrets. Only the core API base URL lives here.
 */

/**
 * Base URL of the cloud core API, without a trailing slash. The value
 * 'same-origin' (the hosted web app is served by the core itself, ADR 0005)
 * means relative requests.
 */
export function apiBaseUrl(): string {
  const raw = process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:8000';
  if (raw === 'same-origin') return '';
  return raw.replace(/\/+$/, '');
}

/** Path the web app is served under (expo-router baseUrl), e.g. '/app'. */
export function appBasePath(): string {
  return (process.env.EXPO_BASE_URL ?? '').replace(/\/+$/, '');
}

/**
 * Fallback display name used only until the owner's `assistant_name`
 * setting has loaded. The real name always comes from the core (never
 * hard-code the assistant's name in UI strings).
 */
export const FALLBACK_ASSISTANT_NAME = 'Assistant';
