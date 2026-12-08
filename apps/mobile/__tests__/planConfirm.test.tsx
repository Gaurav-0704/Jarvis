import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import { ApiError } from '@/api/client';
import type { ApiClient, Me, PlanConfirmation, Spending } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { askFirstText, AskFirst, parseAmount } from '@/spend/AskFirst';
import { PlanConfirm } from '@/tasks/PlanConfirm';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
  useLocalSearchParams: () => ({ id: 't1' }),
  Stack: { Screen: () => null },
}));

const ME: Me = {
  user_id: 'u',
  display_name: 'Owner',
  assistant_name: 'Friday',
  device_id: 'd',
};

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = {
    load: async () => 'jvs_x',
    save: async () => {},
    clear: async () => {},
  };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...api,
  } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

async function press(label: string) {
  await act(async () => {
    fireEvent.press(screen.getByLabelText(label));
  });
}

const PAUSED: PlanConfirmation = {
  id: 'c1',
  estimate_usd: '0.53',
  limit_usd: '0.25',
  expires_at: '2026-12-07T10:15:00Z',
};

describe('Go ahead card (#419)', () => {
  it('shows nothing when no plan is waiting', async () => {
    await mount(<PlanConfirm taskId="t1" version={0} />, {
      taskConfirmation: jest.fn(async () => null),
    });
    await act(async () => {});
    expect(screen.queryByText('Waiting for you')).toBeNull();
  });

  it('says the cost and runs only when asked, with this turn’s id', async () => {
    const confirmPlan = jest.fn(async () => ({ status: 'confirmed' }));
    await mount(<PlanConfirm taskId="t1" version={0} />, {
      taskConfirmation: jest.fn(async () => PAUSED),
      confirmPlan,
    });
    await waitFor(() => expect(screen.getByText('Waiting for you')).toBeTruthy());
    expect(screen.getByText(/up to \$0\.53 of model budget, more than the \$0\.25/)).toBeTruthy();
    expect(confirmPlan).not.toHaveBeenCalled(); // nothing on its own
    await press('Go ahead, up to $0.53');
    expect(confirmPlan).toHaveBeenCalledWith('t1', 'c1');
    expect(screen.getByText('Running, within $0.53.')).toBeTruthy();
    expect(screen.queryByText('Waiting for you')).toBeNull();
  });

  it('Not now hides the card and sends nothing', async () => {
    const confirmPlan = jest.fn();
    await mount(<PlanConfirm taskId="t1" version={0} />, {
      taskConfirmation: jest.fn(async () => PAUSED),
      confirmPlan,
    });
    await waitFor(() => expect(screen.getByText('Waiting for you')).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByText('Not now'));
    });
    expect(screen.queryByText('Waiting for you')).toBeNull();
    expect(confirmPlan).not.toHaveBeenCalled();
  });

  it.each([
    ['other_turn', 'A newer message replaced this plan, so it was not run.'],
    ['stale', 'This plan waited too long and expired. Post again to plan it afresh.'],
    ['used', 'This was already confirmed.'],
  ])('explains a refused id (%s)', async (detail, text) => {
    await mount(<PlanConfirm taskId="t1" version={0} />, {
      taskConfirmation: jest.fn(async () => PAUSED),
      confirmPlan: jest.fn(async () => {
        throw new ApiError(409, detail);
      }),
    });
    await waitFor(() => expect(screen.getByText('Waiting for you')).toBeTruthy());
    await press('Go ahead, up to $0.53');
    expect(screen.getByText(text)).toBeTruthy();
    expect(screen.queryByText('Waiting for you')).toBeNull();
  });
});

describe('Ask before spending setting (#419)', () => {
  const SPENDING: Spending = {
    confirm_above_usd: '0.25',
    default_usd: '0.25',
    is_default: true,
  };

  it('parses amounts to the cent', () => {
    expect(parseAmount('1')).toBe('1.00');
    expect(parseAmount('$0.5')).toBe('0.50');
    expect(parseAmount('0')).toBe('0.00');
    expect(parseAmount('100')).toBe('100.00');
    expect(parseAmount('100.01')).toBeNull();
    expect(parseAmount('0.255')).toBeNull();
    expect(parseAmount('-1')).toBeNull();
    expect(parseAmount('')).toBeNull();
  });

  it('uses the assistant name, never a fixed one', () => {
    expect(askFirstText('0.25', 'Friday')).toMatch(/^Friday asks before a reply that could cost more than \$0\.25/);
    expect(askFirstText('0.00', 'Friday')).toBe('Friday asks before every reply that uses the model.');
  });

  it('saves a new amount and can go back to the default', async () => {
    const setSpending = jest
      .fn()
      .mockResolvedValueOnce({
        ...SPENDING,
        confirm_above_usd: '1.00',
        is_default: false,
      })
      .mockResolvedValueOnce(SPENDING);
    await mount(<AskFirst assistantName="Friday" />, {
      spending: jest.fn(async () => SPENDING),
      setSpending,
    });
    await waitFor(() => expect(screen.getByDisplayValue('0.25')).toBeTruthy());
    expect(screen.getByLabelText('Save amount')).toBeDisabled(); // unchanged
    expect(screen.queryByLabelText('Use the default ($0.25)')).toBeNull();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Ask me first above (US dollars)'), '1');
    });
    await press('Save amount');
    expect(setSpending).toHaveBeenCalledWith('1.00');
    await press('Use the default ($0.25)');
    expect(setSpending).toHaveBeenLastCalledWith(null);
    expect(screen.getByDisplayValue('0.25')).toBeTruthy();
  });

  it('refuses an amount out of range before sending it', async () => {
    const setSpending = jest.fn();
    await mount(<AskFirst assistantName="Friday" />, {
      spending: jest.fn(async () => SPENDING),
      setSpending,
    });
    await waitFor(() => expect(screen.getByDisplayValue('0.25')).toBeTruthy());
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Ask me first above (US dollars)'), '500');
    });
    expect(screen.getByText('An amount from 0 to 100, to the cent.')).toBeTruthy();
    expect(screen.getByLabelText('Save amount')).toBeDisabled();
    expect(setSpending).not.toHaveBeenCalled();
  });
});
