/** The browser-sheet page for native passkey ceremonies (#263, ADR 0023). */
import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { ApiError } from '@/api/client';
import type { ApiClient } from '@/api/client';
import { HandoffPage, handoffFromHash, returnUrl } from '@/auth/HandoffPage';

const JKT = 'a'.repeat(43);
const VH = 'b'.repeat(43);
const STATE = 's'.repeat(32);
const TOKEN = 't'.repeat(43);

describe('the hand-off fragment', () => {
  it('reads a session hand-off and a link hand-off, nothing else', () => {
    expect(handoffFromHash(`#t=${TOKEN}&s=${STATE}`)).toEqual({
      kind: 'session',
      token: TOKEN,
      state: STATE,
    });
    expect(handoffFromHash(`#k=link&j=${JKT}&v=${VH}&s=${STATE}`)).toEqual({
      kind: 'link',
      jkt: JKT,
      verifierHash: VH,
      state: STATE,
    });
    expect(handoffFromHash('')).toBeNull();
    expect(handoffFromHash(`#t=${TOKEN}`)).toBeNull(); // no state
    expect(handoffFromHash(`#t=<script>&s=${STATE}`)).toBeNull();
    expect(handoffFromHash(`#k=link&j=short&v=${VH}&s=${STATE}`)).toBeNull();
  });

  it('returns to the app with the code and the same state', () => {
    expect(returnUrl('c0de', STATE, 'jarvis')).toBe(`jarvis://handoff?code=c0de&state=${STATE}`);
  });
});

function fakeApi(overrides: Record<string, jest.Mock> = {}) {
  return {
    handoffView: jest.fn(async () => ({
      kind: 'approve',
      action: 'email.draft.create',
      summary: 'Gmail draft to sam@example.com',
      risk: 'medium',
      payload: { to: 'sam@example.com', subject: 'Hi' },
    })),
    handoffOptions: jest.fn(async () => ({
      challenge_id: 'c1',
      options: { challenge: 'AQ' },
      payload: { to: 'sam@example.com', subject: 'Hi' },
    })),
    handoffVerify: jest.fn(async () => ({ result_code: 'RESULT' })),
    linkOptions: jest.fn(async () => ({ challenge_id: 'c2', options: { challenge: 'AQ' } })),
    handoffLinkVerify: jest.fn(async () => ({ result_code: 'LINKRESULT' })),
    ...overrides,
  } as unknown as ApiClient & Record<string, jest.Mock>;
}

const passkeys = {
  create: jest.fn(async () => ({ id: 'new' })),
  get: jest.fn(async () => ({ id: 'cred' })),
};

describe('the page', () => {
  it('shows what is approved, then sends the result to the app', async () => {
    const api = fakeApi();
    const finish = jest.fn();
    await render(
      <HandoffPage api={api} passkeys={passkeys} finish={finish} scheme="jarvis" hash={`#t=${TOKEN}&s=${STATE}`} />,
    );
    expect(await screen.findByText('Gmail draft to sam@example.com')).toBeTruthy();
    expect(screen.getByText('to: sam@example.com')).toBeTruthy();
    expect(screen.getByText(/Only continue if you started this in the app/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Approve with a passkey' }));
    });
    expect(api.handoffOptions).toHaveBeenCalledWith(TOKEN);
    expect(api.handoffVerify).toHaveBeenCalledWith(TOKEN, 'c1', { id: 'cred' });
    expect(finish).toHaveBeenCalledWith(`jarvis://handoff?code=RESULT&state=${STATE}`);
  });

  it('links with the app key and verifier from the fragment, never seeing the link', async () => {
    const api = fakeApi();
    const finish = jest.fn();
    await render(
      <HandoffPage
        api={api}
        passkeys={passkeys}
        finish={finish}
        scheme="jarvis"
        hash={`#k=link&j=${JKT}&v=${VH}&s=${STATE}`}
      />,
    );
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Link code'), 'abcd-efgh-jkmn');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Continue with a passkey' }));
    });
    expect(api.linkOptions).toHaveBeenCalledWith('abcd-efgh-jkmn', 'iPhone');
    expect(api.handoffLinkVerify).toHaveBeenCalledWith('c2', { id: 'new' }, JKT, VH);
    expect(finish).toHaveBeenCalledWith(`jarvis://handoff?code=LINKRESULT&state=${STATE}`);
  });

  it('refuses to sign a payload that differs from the one shown', async () => {
    const api = fakeApi({
      handoffOptions: jest.fn(async () => ({
        challenge_id: 'c1',
        options: { challenge: 'AQ' },
        payload: { to: 'eve@example.com', subject: 'Hi' },
      })),
    });
    const finish = jest.fn();
    const get = jest.fn(async () => ({ id: 'cred' }));
    await render(
      <HandoffPage
        api={api}
        passkeys={{ create: passkeys.create, get }}
        finish={finish}
        scheme="jarvis"
        hash={`#t=${TOKEN}&s=${STATE}`}
      />,
    );
    expect(await screen.findByText('Action: email.draft.create')).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Approve with a passkey' }));
    });
    expect(get).not.toHaveBeenCalled();
    expect(finish).not.toHaveBeenCalled();
    expect(screen.getByText(/The proposal changed after you opened it/)).toBeTruthy();
  });

  it('an ended hand-off says to start again, and sends nothing', async () => {
    const api = fakeApi({
      handoffView: jest.fn(async () => Promise.reject(new ApiError(410, 'handoff_ended'))),
    });
    const finish = jest.fn();
    await render(
      <HandoffPage api={api} passkeys={passkeys} finish={finish} hash={`#t=${TOKEN}&s=${STATE}`} />,
    );
    expect(await screen.findByText('This request has ended. Start again in the app.')).toBeTruthy();
    expect(finish).not.toHaveBeenCalled();
  });

  it('without a valid fragment, does nothing', async () => {
    const api = fakeApi();
    await render(<HandoffPage api={api} passkeys={passkeys} finish={jest.fn()} hash="#t=x" />);
    expect(screen.getByText('This page is opened by the app. Start again in the app.')).toBeTruthy();
    expect(api.handoffView).not.toHaveBeenCalled();
  });
});
