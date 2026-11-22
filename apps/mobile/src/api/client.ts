/**
 * Typed client for the cloud core API.
 *
 * The session token goes in a bearer header and is never logged. Error
 * responses map to typed errors so screens can react: 401 means sign in
 * again; 403 `step_up_required` means a passkey step-up, then one retry.
 */
import { apiBaseUrl } from '@/config';

import type { Json } from './webauthn';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`Request failed (${status}): ${detail}`);
    this.name = 'ApiError';
  }
}

export class UnauthorizedError extends ApiError {}
export class StepUpRequiredError extends ApiError {}

export interface Ceremony {
  challenge_id: string;
  options: Json;
}

export interface IssuedSession {
  token: string;
  expires_at: string;
  user_id: string;
  device_id: string;
}

export interface Me {
  user_id: string;
  display_name: string;
  assistant_name: string;
  device_id: string;
}

export interface Device {
  id: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  current: boolean;
}

export interface UserSettings {
  assistant_name: string;
  kill_switch: boolean;
}

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export interface ClientOptions {
  baseUrl?: string;
  /** Initial session token (tests); normally set with `setToken`. */
  token?: string | null;
  fetch?: Fetch;
}

async function detailOf(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    return typeof body.detail === 'string' ? body.detail : res.statusText;
  } catch {
    return res.statusText;
  }
}

export class ApiClient {
  private readonly baseUrl: string;
  private token: string | null;
  private readonly fetchImpl: Fetch;

  constructor(opts: ClientOptions) {
    this.baseUrl = (opts.baseUrl ?? apiBaseUrl()).replace(/\/+$/, '');
    this.token = opts.token ?? null;
    this.fetchImpl = opts.fetch ?? ((input, init) => fetch(input, init));
  }

  /** Set or clear the session token sent as the bearer header. */
  setToken(token: string | null): void {
    this.token = token;
  }

  /** Low-level request. Throws a typed ApiError on any non-2xx response. */
  async request<T>(
    method: string,
    path: string,
    body?: unknown,
    headers: Record<string, string> = {},
  ): Promise<T> {
    const h: Record<string, string> = { Accept: 'application/json', ...headers };
    if (this.token) h.Authorization = `Bearer ${this.token}`;
    if (body !== undefined) h['Content-Type'] = 'application/json';
    const res = await this.fetchImpl(this.baseUrl + path, {
      method,
      headers: h,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!res.ok) {
      const detail = await detailOf(res);
      if (res.status === 401) throw new UnauthorizedError(401, detail);
      if (res.status === 403 && detail === 'step_up_required') {
        throw new StepUpRequiredError(403, detail);
      }
      throw new ApiError(res.status, detail);
    }
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  }

  // Passkey ceremonies (public routes). The bootstrap token is sent only here.
  registerOptions(bootstrapToken: string, displayName: string, deviceName: string) {
    return this.request<Ceremony>(
      'POST',
      '/auth/register/options',
      { display_name: displayName, device_name: deviceName },
      { 'X-Bootstrap-Token': bootstrapToken },
    );
  }

  registerVerify(bootstrapToken: string, challengeId: string, credential: Json) {
    return this.request<IssuedSession>(
      'POST',
      '/auth/register/verify',
      { challenge_id: challengeId, credential },
      { 'X-Bootstrap-Token': bootstrapToken },
    );
  }

  loginOptions() {
    return this.request<Ceremony>('POST', '/auth/login/options');
  }

  loginVerify(challengeId: string, credential: Json) {
    return this.request<IssuedSession>('POST', '/auth/login/verify', {
      challenge_id: challengeId,
      credential,
    });
  }

  // Session
  me() {
    return this.request<Me>('GET', '/auth/me');
  }

  logout() {
    return this.request<void>('POST', '/auth/logout');
  }

  stepUpOptions() {
    return this.request<Ceremony>('POST', '/auth/step-up/options');
  }

  stepUpVerify(challengeId: string, credential: Json) {
    return this.request<void>('POST', '/auth/step-up/verify', {
      challenge_id: challengeId,
      credential,
    });
  }

  // Devices and settings
  devices() {
    return this.request<Device[]>('GET', '/auth/devices');
  }

  settings() {
    return this.request<UserSettings>('GET', '/settings');
  }
}

/**
 * Run `action`. On `step_up_required`, run `stepUp` (a fresh passkey proof)
 * and retry exactly once. Any other error propagates unchanged.
 */
export async function withStepUp<T>(
  action: () => Promise<T>,
  stepUp: () => Promise<void>,
): Promise<T> {
  try {
    return await action();
  } catch (err) {
    if (!(err instanceof StepUpRequiredError)) throw err;
    await stepUp();
    return action();
  }
}
