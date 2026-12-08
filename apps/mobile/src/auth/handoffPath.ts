/**
 * Whether this page is the passkey hand-off route (web only). Its own module
 * so the session code can ask without importing the hand-off page.
 */
export function isHandoffPath(): boolean {
  if (typeof window === 'undefined' || !window.location?.pathname) return false;
  return /\/handoff\/?$/.test(window.location.pathname);
}
