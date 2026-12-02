import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { useState } from 'react';
import { Pressable, Text } from 'react-native';

import type { ApiClient, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { usePaged } from '@/usePaged';

const ME: Me = { user_id: 'u', display_name: 'O', assistant_name: 'A', device_id: 'd' };

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

it('drops a stale response when the list key changes mid-load', async () => {
  const slowOpen = deferred<{ items: string[]; next: null }>();
  const fetches: Record<string, () => Promise<{ items: string[]; next: null }>> = {
    open: () => slowOpen.promise,
    done: async () => ({ items: ['done-task'], next: null }),
  };

  function List() {
    const [key, setKey] = useState('open');
    const list = usePaged<string, never>(key, () => fetches[key]!());
    return (
      <>
        <Pressable accessibilityRole="button" onPress={() => setKey('done')}>
          <Text>switch</Text>
        </Pressable>
        <Text testID="items">{list.loading ? 'loading' : list.items.join(',')}</Text>
      </>
    );
  }

  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = { me: jest.fn(async () => ME), setToken: jest.fn(), newKey: async () => undefined, forgetKey: async () => undefined } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      <List />
    </AuthProvider>,
  );
  await act(async () => {
    fireEvent.press(screen.getByRole('button'));
  });
  await waitFor(() => expect(screen.getByTestId('items')).toHaveTextContent('done-task'));
  // The old "open" response arrives late and must not overwrite the list.
  await act(async () => {
    slowOpen.resolve({ items: ['open-task'], next: null });
  });
  expect(screen.getByTestId('items')).toHaveTextContent('done-task');
});
