import { HandoffPage } from '@/auth/HandoffPage';

/** The browser-sheet page for native passkey ceremonies (#263). The root
 * layout shows it before any sign-in; this route keeps the path known. */
export default function Handoff() {
  return <HandoffPage />;
}
