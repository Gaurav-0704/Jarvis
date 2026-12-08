/**
 * The browser tab's title (#382): "<screen> · <assistant name>", or just the
 * assistant name on Chat. The name is the owner's setting, never hard-coded.
 * Detail pages use a generic word ("Task", "Person", "Email"), not the task
 * title or a person's name, so personal data stays out of browser history.
 */
import { NavigationContext } from 'expo-router/react-navigation';
import { useContext, useEffect } from 'react';
import { Platform } from 'react-native';

import { useAssistantName } from '@/useAssistantName';

export function pageTitle(screen: string | null | undefined, assistant: string): string {
  const s = screen?.trim();
  return s && s !== assistant ? `${s} · ${assistant}` : assistant;
}

/** Set the browser tab's title (web only). */
export function setDocumentTitle(text: string): void {
  if (Platform.OS === 'web' && typeof document !== 'undefined') document.title = text;
}

/** Title the browser tab while this screen is open (and when it's opened again). */
export function usePageTitle(screen: string | null): void {
  const assistant = useAssistantName();
  const navigation = useContext(NavigationContext);
  useEffect(() => {
    const apply = () => setDocumentTitle(pageTitle(screen, assistant));
    if (!navigation || navigation.isFocused()) apply();
    return navigation?.addListener('focus', apply);
  }, [navigation, screen, assistant]);
}
