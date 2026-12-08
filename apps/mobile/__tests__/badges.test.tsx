/** #390 review: the Approvals badge's poll lifecycle. */
import { act, render, screen } from '@testing-library/react-native';
import { AppState, Text } from 'react-native';

import type { ApiClient } from '@/api/client';
import { BADGE_POLL_MS, useApprovalsWaiting } from '@/badges';

function fakeCall(badges: jest.Mock) {
  return (<T,>(fn: (a: ApiClient) => Promise<T>) => fn({ badges } as unknown as ApiClient)) as <T>(
    fn: (a: ApiClient) => Promise<T>,
  ) => Promise<T>;
}

function Badge({ call, owner }: { call: ReturnType<typeof fakeCall>; owner: string | null }) {
  const { waiting } = useApprovalsWaiting(call, owner);
  return <Text testID="n">{String(waiting)}</Text>;
}

const flush = () => act(async () => {});

describe('badge poll', () => {
  const original = AppState.currentState;
  const setState = (value: string | null | undefined) => {
    (AppState as { currentState: string | null | undefined }).currentState = value;
  };
  beforeEach(() => {
    jest.useFakeTimers();
    setState('active');
  });
  afterEach(() => {
    jest.useRealTimers();
    setState(original);
  });

  it('polls in the foreground only', async () => {
    const badges = jest.fn(async () => ({ approvals_waiting: 1 }));
    const call = fakeCall(badges);
    await render(<Badge call={call} owner="a" />);
    await flush();
    expect(badges).toHaveBeenCalledTimes(1);
    setState('background');
    await act(async () => {
      jest.advanceTimersByTime(BADGE_POLL_MS * 3);
    });
    expect(badges).toHaveBeenCalledTimes(1);
    setState('active');
    await act(async () => {
      jest.advanceTimersByTime(BADGE_POLL_MS);
    });
    await flush();
    expect(badges).toHaveBeenCalledTimes(2);
  });

  it('stops polling and shows 0 after sign-out', async () => {
    const badges = jest.fn(async () => ({ approvals_waiting: 4 }));
    const call = fakeCall(badges);
    await render(<Badge call={call} owner="a" />);
    await flush();
    expect(screen.getByTestId('n')).toHaveTextContent('4');
    await screen.rerender(<Badge call={call} owner={null} />);
    expect(screen.getByTestId('n')).toHaveTextContent('0');
    await act(async () => {
      jest.advanceTimersByTime(BADGE_POLL_MS * 3);
    });
    expect(badges).toHaveBeenCalledTimes(1);
  });

  it('another owner sees 0 until their own count arrives', async () => {
    const badges = jest
      .fn()
      .mockResolvedValueOnce({ approvals_waiting: 5 })
      .mockImplementation(() => new Promise(() => undefined)); // owner b's never answers
    const call = fakeCall(badges);
    await render(<Badge call={call} owner="a" />);
    await flush();
    expect(screen.getByTestId('n')).toHaveTextContent('5');
    await screen.rerender(<Badge call={call} owner="b" />);
    await flush();
    expect(screen.getByTestId('n')).toHaveTextContent('0');
  });
});
