/** #380, #624: every detail page has one Back button, named "Back". With
 * history it goes back; opened directly (a reload) it opens its parent tab. */
import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { appHref } from '@/navigation';

import TaskScreen from '../app/task/[id]';
import PersonScreen from '../app/person/[id]';
import EmailScreen from '../app/email/[id]';

const mockReplace = jest.fn();
const mockBack = jest.fn();
let mockCanGoBack = false;
const mockOptions: Record<string, unknown>[] = [];
jest.mock('expo-router', () => {
  const { createElement } = jest.requireActual('react');
  return {
    useRouter: () => ({ push: jest.fn(), replace: mockReplace, back: mockBack, canGoBack: () => mockCanGoBack }),
    useLocalSearchParams: () => ({ id: 'x1' }),
    Stack: {
      Screen: ({ options }: { options: Record<string, unknown> & { headerLeft?: () => unknown } }) => {
        mockOptions.push(options);
        return options.headerLeft ? createElement(() => options.headerLeft!() as never) : null;
      },
    },
  };
});
jest.mock('@/auth/AuthContext', () => ({
  // `state` feeds the page title (#382), which these screens now set too.
  useAuth: () => ({ state: { status: 'signedOut' }, call: () => new Promise(() => undefined) }),
}));

beforeEach(() => {
  mockReplace.mockClear();
  mockBack.mockClear();
  mockOptions.length = 0;
});

describe('back fallback (#380)', () => {
  it.each([
    ['task', TaskScreen, '/tasks'],
    ['person', PersonScreen, '/people'],
    ['email', EmailScreen, '/inbox'],
  ])('a %s page with no history goes back to its tab', async (_name, Page, parent) => {
    mockCanGoBack = false;
    await render(<Page />);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Back' }));
    });
    expect(mockReplace).toHaveBeenCalledWith(appHref(parent)); // base path kept on web (#363)
  });

  it('with history, Back goes back, and the library\u2019s own arrow is off', async () => {
    mockCanGoBack = true;
    await render(<TaskScreen />);
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Back' }));
    });
    expect(mockBack).toHaveBeenCalled();
    expect(mockReplace).not.toHaveBeenCalled();
    expect(mockOptions.at(-1)).toMatchObject({ headerBackVisible: false });
  });
});
