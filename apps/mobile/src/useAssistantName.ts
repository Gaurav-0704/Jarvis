import { useAuth } from '@/auth/AuthContext';
import { FALLBACK_ASSISTANT_NAME } from '@/config';

/**
 * The owner's assistant name, from the core (`/auth/me`). Never hard-code
 * it in UI strings (CLAUDE.md); the fallback only shows before sign-in.
 */
export function useAssistantName(): string {
  const { state } = useAuth();
  return state.status === 'signedIn' ? state.me.assistant_name : FALLBACK_ASSISTANT_NAME;
}
