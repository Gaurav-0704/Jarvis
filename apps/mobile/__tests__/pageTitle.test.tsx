/** #382: the browser tab title names the screen and the owner's assistant. */
import { render } from '@testing-library/react-native';
import { Platform } from 'react-native';

import { pageTitle, usePageTitle } from '@/pageTitle';

jest.mock('@/useAssistantName', () => ({ useAssistantName: () => 'Friday' }));

function Page({ name }: { name: string | null }) {
  usePageTitle(name);
  return null;
}

describe('page title', () => {
  it('is "<screen> · <assistant>", or the assistant alone', () => {
    expect(pageTitle('Tasks', 'Friday')).toBe('Tasks · Friday');
    expect(pageTitle(null, 'Friday')).toBe('Friday');
    expect(pageTitle('  ', 'Friday')).toBe('Friday');
    expect(pageTitle('Friday', 'Friday')).toBe('Friday');
  });

  it('a detail page sets it on the web, and leaves native alone', async () => {
    const doc = { title: 'Assistant' };
    (globalThis as { document?: unknown }).document = doc;
    const os = Platform.OS;
    try {
      Platform.OS = 'web';
      await render(<Page name="Task" />);
      expect(doc.title).toBe('Task · Friday');
      Platform.OS = 'ios';
      doc.title = 'unchanged';
      await render(<Page name="Person" />);
      expect(doc.title).toBe('unchanged');
    } finally {
      Platform.OS = os;
      delete (globalThis as { document?: unknown }).document;
    }
  });
});
