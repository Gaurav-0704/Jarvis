/**
 * Session state for the app: loading, signed out, or signed in (with `/auth/me`).
 *
 * - Any 401 from the core clears the stored token and returns to sign-in.
 * - `call()` wraps protected requests: it handles 401, and on
 *   `step_up_required` it runs a passkey step-up and retries once.
 * - The bootstrap token is held only for the duration of registration and
 *   is never stored.
 * - Each sign-in (login, first-owner setup, recovery) makes a new session
 *   key first, so the new session is bound to it (#17); sign-out drops it.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Platform } from 'react-native';

import { ApiClient, ApiError, ClockSkewError, UnauthorizedError, withStepUp } from '@/api/client';
import type { Approval, IssuedSession, Me } from '@/api/client';
import { defaultProver } from '@/api/dpop';
import { createPasskey, getPasskey } from '@/api/webauthn';
import { unsubscribe as unsubscribeBrowserPush } from '@/push/webPush';
import { sendingName } from '@/settings';

import { isHandoffPath } from './handoffPath';
import { defaultKeep, tokenStore as defaultStore } from './tokenStore';
import type { TokenStore } from './tokenStore';

const signedOutListeners = new Set<() => void>();

/** Run `fn` each time the session ends (sign-out, or a 401). State kept
 * outside React for one owner, like the Gmail callback's redemption, must
 * not reach the next sign-in (#387 review). Returns the unsubscribe. */
export function onSignedOut(fn: () => void): () => void {
  signedOutListeners.add(fn);
  return () => {
    signedOutListeners.delete(fn);
  };
}

export type AuthState =
  /** `resuming`: a saved session is being checked (`/auth/me` in flight).
   * The app mounts its screens hidden meanwhile, so their code and data
   * load in parallel with the check instead of after it (#384). */
  | { status: 'loading'; resuming?: boolean }
  | { status: 'signedOut' }
  /** A saved session exists but the server couldn't be reached (not a 401). */
  | { status: 'unreachable' }
  /** The device clock is too far off for the server to accept it (#113). */
  | { status: 'clockWrong' }
  | { status: 'signedIn'; me: Me };

export interface Passkeys {
  create: typeof createPasskey;
  get: typeof getPasskey;
}

export interface AuthContextValue {
  state: AuthState;
  api: ApiClient;
  /** "Keep me signed in on this device" for the next sign-in (ADR 0041).
   * Defaults to on in the Home Screen app, off in a browser tab. */
  keepSignedIn: boolean;
  setKeepSignedIn(keep: boolean): void;
  signIn(): Promise<void>;
  register(input: { bootstrapToken: string; displayName: string; deviceName: string }): Promise<void>;
  /** Spend a recovery code, create a passkey on this device, sign in. */
  recover(input: { code: string; deviceName: string }): Promise<void>;
  /** New device, step 1 (#45): spend a link code, create a passkey here and
   * commit to this device's key. Returns what to show while the owner
   * confirms on a signed-in device. */
  startLink(input: { code: string; deviceName: string }): Promise<{ linkId: string; match: string }>;
  /** New device, step 2: ask once whether the owner confirmed. Signs in on
   * "signed_in"; "ended" means refused or expired. */
  claimLink(linkId: string): Promise<'signed_in' | 'waiting' | 'ended' | 'added'>;
  signOut(): Promise<void>;
  stepUp(): Promise<void>;
  refresh(): Promise<void>;
  /** Register another passkey on this account (step-up handled). */
  addPasskey(deviceName: string): Promise<void>;
  /** Run a protected request with 401 and step-up handling. */
  call<T>(fn: (api: ApiClient) => Promise<T>): Promise<T>;
  /** Approve one proposal with a passkey over its exact contents (ADR 0022).
   * With ``shown``, refuses to sign if the server's payload differs from it. */
  approve(approvalId: string, shown?: Record<string, unknown> | null): Promise<Approval>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** Sorted-key JSON, to compare a payload with what was shown. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    );
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`;
  }
  return JSON.stringify(value ?? null);
}

/** Remove this browser's push subscription, if the platform has one. */
async function unsubscribePush(): Promise<void> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  await unsubscribeBrowserPush();
}

export interface AuthProviderProps {
  children: ReactNode;
  /** Test seams; production uses the defaults. */
  store?: TokenStore;
  passkeys?: Passkeys;
  makeClient?: () => ApiClient;
}

/**
 * Web: check a saved session as soon as this module loads, before React's
 * first render, instead of from the provider's effect a few hundred ms
 * later (#384). The provider adopts this client and answer when it uses
 * the default store and client; tests (with seams) never see it. Not on
 * the passkey hand-off page: it runs without a session and shows none.
 */
const early: { api: ApiClient; check: Promise<{ token: string; me: Promise<Me> } | null> } | null =
  Platform.OS === 'web' && !isHandoffPath() ? startEarly() : null;

function startEarly() {
  const api = new ApiClient({ prover: defaultProver() });
  const check = (async () => {
    const token = await defaultStore.load();
    if (!token) return null;
    api.setToken(token);
    const me = api.me();
    me.catch(() => undefined); // handled where the provider awaits it
    return { token, me };
  })().catch(() => null);
  return { api, check };
}

/** The early check's answer for `token`, once (later checks ask again). */
let earlyUsed = false;
async function takeEarly(api: ApiClient, token: string): Promise<{ me: Promise<Me> } | null> {
  if (!early || earlyUsed || api !== early.api) return null;
  earlyUsed = true;
  const result = await early.check;
  // Wrapped: an async function would otherwise wait for `me` itself.
  return result && result.token === token ? { me: result.me } : null;
}

export function AuthProvider({ children, store = defaultStore, passkeys, makeClient }: AuthProviderProps) {
  const [state, setState] = useState<AuthState>({ status: 'loading' });
  const [keepSignedIn, setKeepSignedIn] = useState(defaultKeep);
  const keys = useMemo<Passkeys>(
    () => passkeys ?? { create: createPasskey, get: getPasskey },
    [passkeys],
  );
  const api = useMemo(() => {
    if (makeClient) return makeClient();
    if (early && store === defaultStore) return early.api;
    return new ApiClient({ prover: defaultProver() });
  }, [makeClient, store]);

  const signedOut = useCallback(async () => {
    api.setToken(null);
    await api.forgetKey().catch(() => undefined);
    await store.clear();
    for (const fn of [...signedOutListeners]) fn();
    setState({ status: 'signedOut' });
  }, [api, store]);

  const loadMeFrom = useCallback(
    async (pending: Promise<Me>) => {
      try {
        const me = await pending;
        // The server is the authority (ADR 0041): a session it doesn't keep
        // (e.g. after the kill switch) has no stored copy here.
        if (!me.kept) await store.unkeep?.().catch(() => undefined);
        setState({ status: 'signedIn', me });
      } catch (err) {
        if (err instanceof UnauthorizedError) return signedOut();
        if (err instanceof ClockSkewError) return setState({ status: 'clockWrong' });
        throw err;
      }
    },
    [store, signedOut],
  );

  const loadMe = useCallback(() => loadMeFrom(api.me()), [api, loadMeFrom]);

  const adopt = useCallback(
    async (session: IssuedSession) => {
      api.setToken(session.token);
      await store.save(session.token, session.kept ? { expiresAt: session.expires_at } : null);
      await loadMe();
    },
    [api, store, loadMe],
  );

  useEffect(() => {
    let active = true;
    (async () => {
      const saved = await store.load();
      if (!active) return;
      if (!saved) return setState({ status: 'signedOut' });
      api.setToken(saved);
      setState({ status: 'loading', resuming: true });
      const me = (await takeEarly(api, saved))?.me ?? api.me();
      // Only a 401 (handled in loadMeFrom) signs out; a network blip must not.
      await loadMeFrom(me).catch(() => setState({ status: 'unreachable' }));
    })();
    return () => {
      active = false;
    };
  }, [api, store, loadMeFrom]);

  const signIn = useCallback(async () => {
    const ceremony = await api.loginOptions();
    const credential = await keys.get(ceremony.options);
    await api.newKey();
    const session = await api.loginVerify(ceremony.challenge_id, credential, keepSignedIn);
    await adopt(session);
  }, [api, keys, adopt, keepSignedIn]);

  const register = useCallback<AuthContextValue['register']>(
    async ({ bootstrapToken, displayName, deviceName }) => {
      const ceremony = await api.registerOptions(bootstrapToken, displayName, deviceName);
      const credential = await keys.create(ceremony.options);
      await api.newKey();
      const session = await api.registerVerify(
        bootstrapToken,
        ceremony.challenge_id,
        credential,
        keepSignedIn,
      );
      await adopt(session);
    },
    [api, keys, adopt, keepSignedIn],
  );

  const recover = useCallback<AuthContextValue['recover']>(
    async ({ code, deviceName }) => {
      const ceremony = await api.recoverOptions(code, deviceName);
      const credential = await keys.create(ceremony.options);
      await api.newKey();
      const session = await api.recoverVerify(ceremony.challenge_id, credential);
      await adopt({ ...session, kept: false }); // recovery is never kept (ADR 0041)
    },
    [api, keys, adopt],
  );

  const startLink = useCallback<AuthContextValue['startLink']>(
    async ({ code, deviceName }) => {
      // Only this call sends the name: its 422 is the name (#528).
      const ceremony = await sendingName(api.linkOptions(code, deviceName));
      const credential = await keys.create(ceremony.options);
      // The key made here proves this device at verify and again at claim.
      await api.newKey();
      const verified = await api.linkVerify(ceremony.challenge_id, credential);
      return { linkId: verified.link_id, match: verified.match };
    },
    [api, keys],
  );

  const claimLink = useCallback<AuthContextValue['claimLink']>(
    async (linkId) => {
      try {
        const result = await api.linkClaim(linkId, keepSignedIn);
        if ('token' in result) {
          await adopt(result);
          return 'signed_in';
        }
        return 'waiting';
      } catch (err) {
        if (err instanceof ApiError && err.status === 410) {
          // 'added': confirmed, but the claim window passed: sign in with the passkey.
          return err.detail === 'added' ? 'added' : 'ended';
        }
        throw err;
      }
    },
    [api, adopt, keepSignedIn],
  );

  const signOut = useCallback(async () => {
    // The core also drops this device's push subscription on logout; here
    // we remove it from the browser too (best effort, web only).
    await unsubscribePush().catch(() => undefined);
    try {
      await api.logout();
    } catch {
      // Already invalid on the server: clearing locally is enough.
    }
    await signedOut();
  }, [api, signedOut]);

  const stepUp = useCallback(async () => {
    const ceremony = await api.stepUpOptions();
    const credential = await keys.get(ceremony.options);
    await api.stepUpVerify(ceremony.challenge_id, credential);
  }, [api, keys]);

  const call = useCallback(
    async <T,>(fn: (client: ApiClient) => Promise<T>): Promise<T> => {
      try {
        return await withStepUp(() => fn(api), stepUp);
      } catch (err) {
        if (err instanceof UnauthorizedError) await signedOut();
        throw err;
      }
    },
    [api, stepUp, signedOut],
  );

  const addPasskey = useCallback(
    async (deviceName: string) => {
      const ceremony = await call((client) => client.addDeviceOptions(deviceName));
      const credential = await keys.create(ceremony.options);
      await call((client) => client.addDeviceVerify(ceremony.challenge_id, credential));
    },
    [call, keys],
  );

  const approve = useCallback(
    (approvalId: string, shown?: Record<string, unknown> | null) =>
      call(async (client) => {
        const ceremony = await client.approveOptions(approvalId);
        if (shown && canonical(ceremony.payload) !== canonical(shown)) {
          throw new Error('This request changed since it was shown. Reload Approvals and check it again.');
        }
        const credential = await keys.get(ceremony.options);
        return client.approveVerify(approvalId, ceremony.challenge_id, credential);
      }),
    [call, keys],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      api,
      keepSignedIn,
      setKeepSignedIn,
      signIn,
      register,
      recover,
      startLink,
      claimLink,
      signOut,
      stepUp,
      refresh: loadMe,
      addPasskey,
      call,
      approve,
    }),
    [
      state,
      api,
      keepSignedIn,
      signIn,
      register,
      recover,
      startLink,
      claimLink,
      signOut,
      stepUp,
      loadMe,
      addPasskey,
      call,
      approve,
    ],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** Access the auth context. Throws outside `AuthProvider`. */
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
