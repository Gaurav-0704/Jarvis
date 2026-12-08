/**
 * The early session check (#384) starts when the session module loads, but
 * not on the passkey hand-off page (#404 review): that page runs without a
 * session and never shows one, so it must not send `/auth/me`.
 */
function loadAt(path: string) {
  window.history.replaceState(null, '', path);
  const load = jest.fn(async () => null);
  jest.isolateModules(() => {
    jest.doMock('@/auth/tokenStore', () => ({
      tokenStore: { load, save: jest.fn(), clear: jest.fn() },
    }));
    // A fresh copy of the module, loaded at `path` (import() can't isolate).
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require('@/auth/AuthContext');
  });
  return load;
}

afterEach(() => {
  jest.resetModules();
  window.history.replaceState(null, '', '/');
});

it('checks a saved session as soon as the app loads', () => {
  expect(loadAt('/app/settings')).toHaveBeenCalledTimes(1);
});

it('does not on the hand-off page', () => {
  expect(loadAt('/app/handoff')).not.toHaveBeenCalled();
  expect(loadAt('/app/handoff/')).not.toHaveBeenCalled();
});
