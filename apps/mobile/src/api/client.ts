/**
 * Typed client for the cloud core API.
 *
 * The session token is never logged. With a prover (web), every request
 * also carries a proof signed by this tab's session key (#17, ADR 0016) and
 * the token goes in a `DPoP` authorization header; the core refuses a token
 * without its key. Error responses map to typed errors so screens can
 * react: 401 means sign in again; 403 `step_up_required` means a passkey
 * step-up, then one retry. A 401 `proof_clock` means only this device's
 * clock is off (#113): the proof is re-signed on the server's time and the
 * request retried once; if that fails too, ClockSkewError (not a sign-out).
 */
import { apiBaseUrl } from '@/config';
import { markReachable, markUnreachable } from '@/offline/status';

import type { Prover } from './dpop';
import type { Json } from './webauthn';

/** A rate with its Wilson 95% interval (#62). */
export type EvalRate = { hits: number; n: number; rate: number | null; ci95: [number, number] | null };

/** One verifier model's results in a verifier eval run (#62). */
export type EvalTier = {
  role: string;
  model: string;
  results: number;
  failed_calls: string[];
  catch: EvalRate;
  catch_by_error: Record<string, EvalRate>;
  false_alarm: EvalRate;
  cost_usd: string;
  cost_per_result_usd: string;
};

/** A verifier eval run (#62). Amounts are decimal strings in USD. */
export type EvalRun = {
  id: string;
  status: 'queued' | 'running' | 'done' | 'failed';
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  fixtures_version: number;
  estimate_usd: string;
  cost_usd: string | null;
  failure: string | null;
  report: { fixtures_version: number; tiers: { routine: EvalTier; high: EvalTier } } | null;
};

/** A deletion receipt (#164): counts and codes only. */
export type DeletionReceipt = {
  id: string;
  created_at: string;
  counts: Record<string, number>;
  revocation: 'revoked' | 'failed' | 'not_configured';
  audit_seq: number;
  audit_hash: string;
};

/** The Gmail read-only connection, as Settings shows it (#161). */
/** An email check on open (#349). */
export type EmailCheck = {
  result: 'checking' | 'recently_checked' | 'stopped' | 'not_connected' | 'idle';
  checking: boolean;
};

/** The owner's daily email reading limit (#351); `effective` is the lower
 * of it and the server's ceiling. */
export type EmailReading = { daily_limit: number; server_cap: number; effective: number };

/** The ask-first amount (ADR 0043 D4, #419): USD strings, to the cent. */
export type Spending = { confirm_above_usd: string; default_usd: string; is_default: boolean };

/** A turn paused before it runs, waiting for "Go ahead" (ADR 0043 D4). */
export type PlanConfirmation = { id: string; estimate_usd: string; limit_usd: string; expires_at: string };

export type GoogleStatus = {
  configured: boolean;
  connected: boolean;
  status: 'active' | 'needs_reconnect' | null;
  account: string | null;
  last_sync_at: string | null;
  last_sync_outcome: string | null;
  emails: number;
  open_items: number;
  drafts_enabled?: boolean;
  calendar_enabled?: boolean;
  receipts: DeletionReceipt[];
};

/** One synced email, as the owner would see it (visible text only). */
export type EmailView = {
  id: string;
  received_at: string;
  sender: string;
  subject: string;
  body: string;
  flags: string[];
  read_status: string;
  items: {
    id: string;
    kind: 'bill' | 'meeting' | 'order' | 'deadline';
    on_date: string | null;
    at_time: string | null;
    amount: string | null;
    currency: string | null;
    status: string;
  }[];
};

/** The caller gave up waiting (its AbortSignal fired); the server may still have acted. */
export class RequestTimeoutError extends Error {
  constructor() {
    super('The request took too long.');
    this.name = 'RequestTimeoutError';
  }
}

/** One row of the Inbox (#391): no sender address and no body. */
export type InboxEmail = {
  id: string;
  received_at: string;
  sender_domain: string;
  subject: string;
  read_status: string;
  /** Why a skipped email wasn't read; null unless skipped. */
  skip_reason: 'category' | 'lookup_failed' | null;
  items: EmailView['items'];
};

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

/** The core's detail for a proof whose only fault is its time (#113). */
export const PROOF_CLOCK = 'proof_clock';

/** This device's clock is too far off for the core to accept its proofs. */
export class ClockSkewError extends ApiError {
  constructor() {
    super(401, PROOF_CLOCK);
    this.name = 'ClockSkewError';
    this.message = CLOCK_MESSAGE;
  }
}

/** What the owner is told when the device clock is wrong (#113). */
export const CLOCK_MESSAGE =
  "This device's clock is wrong, so the server can't check that requests come from it. " +
  'Set the date and time to update automatically, then try again.';
export class StepUpRequiredError extends ApiError {}

/** A clock 401 with the server's time, before the one retry. */
class SkewWithTime extends ClockSkewError {
  constructor(readonly serverSeconds: number) {
    super();
  }
}

export interface Ceremony {
  challenge_id: string;
  options: Json;
}

export interface LinkStart {
  link_id: string;
  /** Shown once; never stored by the core. */
  code: string;
  expires_at: string;
}

export type LinkState =
  | 'open'
  | 'redeemed'
  | 'verified'
  | 'confirmed'
  | 'claimed'
  | 'rejected'
  | 'cancelled'
  | 'failed'
  | 'expired';

export interface LinkStatus {
  link_id: string;
  status: LinkState;
  /** The new device's name: untrusted text, shown as a name only. */
  device_name: string | null;
  match: string | null;
  expires_at: string;
}

export interface LinkVerified {
  link_id: string;
  match: string;
}

/** What a native hand-off is for (#263): the page says it before the prompt. */
export interface HandoffView {
  kind: 'step_up' | 'approve' | 'link';
  action: string | null;
  summary: string | null;
  risk: string | null;
  payload: Json | null;
}

export interface IssuedSession {
  token: string;
  expires_at: string;
  user_id: string;
  device_id: string;
  /** "Keep me signed in on this device" (ADR 0041). */
  kept?: boolean;
}

export interface RecoveryStatus {
  remaining: number;
  created_at: string | null;
}

export interface Me {
  user_id: string;
  display_name: string;
  assistant_name: string;
  device_id: string;
  /** Whether this session is kept (ADR 0041). */
  kept?: boolean;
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
  time_zone?: string;
}

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export interface ClientOptions {
  baseUrl?: string;
  /** Initial session token (tests); normally set with `setToken`. */
  token?: string | null;
  fetch?: Fetch;
  /** Signs proofs of possession (web); none means plain bearer (tests). */
  prover?: Prover | null;
}

async function detailOf(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    return typeof body.detail === 'string' ? body.detail : res.statusText;
  } catch {
    return res.statusText;
  }
}

/** How long a push config read is reused (`ApiClient.pushConfig`). */
export const PUSH_CONFIG_REUSE_MS = 5000;

export class ApiClient {
  private readonly baseUrl: string;
  private token: string | null;
  private readonly fetchImpl: Fetch;
  private readonly prover: Prover | null;
  /** GETs in flight, so two screens asking at once share one request. */
  private readonly inflight = new Map<string, Promise<unknown>>();
  /** The last push config read, reused briefly (see `pushConfig`). */
  private recentPushConfig: { key: string; at: number; value: Promise<PushConfig> } | null = null;

  constructor(opts: ClientOptions) {
    this.baseUrl = (opts.baseUrl ?? apiBaseUrl()).replace(/\/+$/, '');
    this.token = opts.token ?? null;
    this.fetchImpl = opts.fetch ?? ((input, init) => fetch(input, init));
    this.prover = opts.prover ?? null;
  }

  /** Set or clear the session token. */
  setToken(token: string | null): void {
    this.token = token;
  }

  /** A new session key before a sign-in: the new session binds to it. */
  async newKey(): Promise<void> {
    await this.prover?.rotate();
  }

  /** Drop the session key (sign-out). */
  async forgetKey(): Promise<void> {
    await this.prover?.forget();
  }

  /** Low-level request. Throws a typed ApiError on any non-2xx response.
   *
   * A plain GET already in flight for the same path and session is shared
   * rather than sent twice (#384: Settings asked for `/push/config` twice
   * on open). Writes, GETs with extra headers and requests with an abort
   * signal (one caller giving up must not cancel another) are always sent. */
  request<T>(
    method: string,
    path: string,
    body?: unknown,
    headers: Record<string, string> = {},
    signal?: AbortSignal,
  ): Promise<T> {
    if (
      method !== 'GET' ||
      body !== undefined ||
      Object.keys(headers).length > 0 ||
      signal !== undefined
    ) {
      // A push write may change what the push config says about this device.
      if (method !== 'GET' && path.startsWith('/push')) this.recentPushConfig = null;
      return this.sendOnce<T>(method, path, body, headers, signal);
    }
    const key = `${this.token ?? ''} ${path}`;
    const pending = this.inflight.get(key);
    if (pending) return pending as Promise<T>;
    const sent = this.sendOnce<T>(method, path, body, headers).finally(() => {
      if (this.inflight.get(key) === sent) this.inflight.delete(key);
    });
    this.inflight.set(key, sent);
    return sent;
  }

  /** One request, sent again once if the core refused only the clock. */
  private async sendOnce<T>(
    method: string,
    path: string,
    body: unknown,
    headers: Record<string, string>,
    signal?: AbortSignal,
  ): Promise<T> {
    try {
      return await this.send<T>(method, path, body, headers, signal);
    } catch (err) {
      // The core refuses a proof before it does anything else, so a request
      // refused for the clock alone is safe to send again (#113).
      if (!(err instanceof ClockSkewError) || !this.prover?.syncClock) throw err;
      const serverSeconds = err instanceof SkewWithTime ? err.serverSeconds : NaN;
      if (!Number.isFinite(serverSeconds)) throw new ClockSkewError();
      this.prover.syncClock(serverSeconds);
      try {
        return await this.send<T>(method, path, body, headers, signal);
      } catch (again) {
        if (again instanceof ClockSkewError) throw new ClockSkewError();
        throw again;
      }
    }
  }

  private async send<T>(
    method: string,
    path: string,
    body: unknown,
    headers: Record<string, string>,
    signal?: AbortSignal,
  ): Promise<T> {
    const h: Record<string, string> = { Accept: 'application/json', ...headers };
    const url = this.baseUrl + path;
    if (this.prover) {
      h.DPoP = await this.prover.proof(method, url, this.token);
      if (this.token) h.Authorization = `DPoP ${this.token}`;
    } else if (this.token) {
      h.Authorization = `Bearer ${this.token}`;
    }
    if (body !== undefined) h['Content-Type'] = 'application/json';
    let res: Response;
    try {
      res = await this.fetchImpl(url, {
        method,
        headers: h,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
    } catch (err) {
      if (signal?.aborted) throw new RequestTimeoutError(); // gave up, not unreachable
      markUnreachable(); // the laptop may be asleep (#145)
      throw err;
    }
    markReachable();
    if (!res.ok) {
      const detail = await detailOf(res);
      if (res.status === 401 && detail === PROOF_CLOCK) {
        throw new SkewWithTime(Number(res.headers.get('Server-Time') ?? NaN));
      }
      if (res.status === 401) throw new UnauthorizedError(401, detail);
      if (res.status === 403 && detail === 'step_up_required') {
        throw new StepUpRequiredError(403, detail);
      }
      throw new ApiError(res.status, detail);
    }
    if (res.status === 204) return undefined as T;
    try {
      return (await res.json()) as T;
    } catch (err) {
      if (signal?.aborted) throw new RequestTimeoutError(); // gave up mid-body
      throw err;
    }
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

  registerVerify(bootstrapToken: string, challengeId: string, credential: Json, keep = false) {
    return this.request<IssuedSession>(
      'POST',
      '/auth/register/verify',
      { challenge_id: challengeId, credential, keep },
      { 'X-Bootstrap-Token': bootstrapToken },
    );
  }

  loginOptions() {
    return this.request<Ceremony>('POST', '/auth/login/options');
  }

  loginVerify(challengeId: string, credential: Json, keep = false) {
    return this.request<IssuedSession>('POST', '/auth/login/verify', {
      challenge_id: challengeId,
      credential,
      keep,
    });
  }

  // Recovery codes (#16). Redeeming is public; the code is sent only here.
  recoverOptions(code: string, deviceName: string) {
    return this.request<Ceremony>('POST', '/auth/recover/options', {
      code,
      device_name: deviceName,
    });
  }

  recoverVerify(challengeId: string, credential: Json) {
    return this.request<IssuedSession>('POST', '/auth/recover/verify', {
      challenge_id: challengeId,
      credential,
    });
  }

  recoveryStatus() {
    return this.request<RecoveryStatus>('GET', '/auth/recovery-codes');
  }

  /** A new set (step-up). Shown once: never store or log the result. */
  newRecoveryCodes() {
    return this.request<{ codes: string[] }>('POST', '/auth/recovery-codes');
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

  // Google, Gmail read-only (#161, #164)
  googleStatus() {
    return this.request<GoogleStatus>('GET', '/google');
  }

  /** Start connecting, or change what's allowed (step-up). Returns Google's
   * consent page URL for exactly the chosen scopes. */
  googleConnect(choice: { drafts?: boolean; calendar?: boolean } = {}) {
    return this.request<{ authorization_url: string }>('POST', '/google/connect', {
      drafts: choice.drafts ?? false,
      calendar: choice.calendar ?? false,
    });
  }

  /** Propose a Gmail draft reply in the owner's own words (not sent). */
  replyDraft(emailId: string, body: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/email/${encodeURIComponent(emailId)}/reply-draft`,
      { body },
    );
  }

  /** Propose an event on the assistant's calendar from a meeting item. */
  proposeEvent(itemId: string, durationMinutes = 60) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/email/items/${encodeURIComponent(itemId)}/propose-event`,
      { duration_minutes: durationMinutes },
    );
  }

  /** Close an open email item (#160): done, or dismissed. It leaves the
   * checklist, briefs and nudges; the core records it in the activity log. */
  closeEmailItem(itemId: string, how: 'done' | 'dismiss') {
    return this.request<EmailView['items'][number]>(
      'POST',
      `/email/items/${encodeURIComponent(itemId)}/${how}`,
    );
  }

  /** Propose reading up to five web pages for research (ADR 0028). Nothing
   * is fetched until the owner signs the card; then only the executor fetches. */
  proposeWebFetch(urls: string[], taskId?: string) {
    return this.request<{ approval_id: string; urls: string[] }>('POST', '/web/fetch', {
      urls,
      ...(taskId ? { task_id: taskId } : {}),
    });
  }

  /** Delete the text of a task's fetched pages (#269); the record stays. */
  purgeWebPages(taskId: string) {
    return this.request<{ purged: number }>('POST', '/web/pages/purge', { task_id: taskId });
  }

  /** Pages fetched for a task: metadata only, never page text. */
  webPages(taskId: string) {
    return this.request<{ items: WebPage[]; retention_days: number }>(
      'GET',
      `/web/pages?task_id=${encodeURIComponent(taskId)}`,
    );
  }

  // Signed approvals (ADR 0022). Approving is a passkey ceremony over the
  // exact proposal; rejecting needs the session only.
  approveOptions(id: string) {
    return this.request<Ceremony & { payload: Record<string, unknown> }>(
      'POST',
      `/approvals/${encodeURIComponent(id)}/approve/options`,
    );
  }

  approveVerify(id: string, challengeId: string, credential: Json) {
    return this.request<Approval>('POST', `/approvals/${encodeURIComponent(id)}/approve/verify`, {
      challenge_id: challengeId,
      credential,
    });
  }

  rejectApproval(id: string) {
    return this.request<Approval>('POST', `/approvals/${encodeURIComponent(id)}/reject`);
  }

  /** A fresh proposal for an action a stop switch refused (#370). It needs
   * its own passkey approval; the refused one is never retried. */
  proposeAgain(id: string) {
    return this.request<Approval>('POST', `/approvals/${encodeURIComponent(id)}/propose-again`);
  }

  /** "Stop all outbound" (#70). */
  outbound() {
    return this.request<{ stopped: boolean }>('GET', '/settings/outbound');
  }

  setOutbound(stopped: boolean) {
    return this.request<{ stopped: boolean }>('PUT', '/settings/outbound', { stopped });
  }

  /** Finish connecting with what Google put on the callback URL. */
  googleCallback(code: string, state: string, signal?: AbortSignal) {
    return this.request<{ connected: boolean; account: string; reconnected: boolean }>(
      'POST',
      '/google/callback',
      { code, state },
      {},
      signal,
    );
  }

  /** Disconnect = delete. Returns the deletion receipt. */
  googleDisconnect() {
    return this.request<DeletionReceipt>('POST', '/google/disconnect');
  }

  /** Check email now, on app open (#349). The server allows one every 2
   * minutes and never queues a second sync or read. */
  checkEmail() {
    return this.request<EmailCheck>('POST', '/google/check');
  }

  /** Whether an email check (sync or read) is still running (#349). */
  emailCheckStatus() {
    return this.request<EmailCheck>('GET', '/google/check');
  }

  /** "Emails read per day" (#351). */
  emailReading() {
    return this.request<EmailReading>('GET', '/settings/email');
  }

  /** Raising the limit needs a passkey check (handled by `call`). */
  setEmailReading(dailyLimit: number) {
    return this.request<EmailReading>('PUT', '/settings/email', { daily_limit: dailyLimit });
  }

  /** The ask-first amount (#419). */
  spending() {
    return this.request<Spending>('GET', '/settings/spending');
  }

  /** Raising it needs a passkey check (handled by `call`); null = default. */
  setSpending(confirmAboveUsd: string | null) {
    return this.request<Spending>('PUT', '/settings/spending', { confirm_above_usd: confirmAboveUsd });
  }

  /** Recent synced emails, newest first (#391). */
  emails(cursor?: string | null) {
    return this.request<Page<InboxEmail>>('GET', `/email${qs({ cursor })}`);
  }

  email(id: string) {
    return this.request<EmailView>('GET', `/email/${encodeURIComponent(id)}`);
  }

  // Devices and settings
  devices() {
    return this.request<Device[]>('GET', '/auth/devices');
  }

  settings() {
    return this.request<UserSettings>('GET', '/settings');
  }

  updateSettings(assistantName: string) {
    return this.request<UserSettings>('PATCH', '/settings', { assistant_name: assistantName });
  }

  /** On: immediate. Off: the core requires a recent passkey (step-up). */
  setKillSwitch(enabled: boolean) {
    return this.request<UserSettings>('PUT', '/settings/kill-switch', { enabled });
  }

  revokeDevice(id: string) {
    return this.request<void>('DELETE', `/auth/devices/${encodeURIComponent(id)}`);
  }

  // Link a new device (#45). A signed-in device starts a link and confirms
  // or refuses it; the new device redeems the code, registers, and claims.
  linkStart() {
    return this.request<LinkStart>('POST', '/auth/links');
  }

  linkStatus(linkId: string) {
    return this.request<LinkStatus>('GET', `/auth/links/${encodeURIComponent(linkId)}`);
  }

  /** Confirm with the number the new device shows, typed by the owner (the
   * signed-in device is never sent it). A wrong number is a 400. */
  linkConfirm(linkId: string, match: string) {
    return this.request<void>('POST', `/auth/links/${encodeURIComponent(linkId)}/confirm`, { match });
  }

  linkRefuse(linkId: string) {
    return this.request<void>('DELETE', `/auth/links/${encodeURIComponent(linkId)}`);
  }

  linkOptions(code: string, deviceName: string) {
    return this.request<Ceremony>('POST', '/auth/link/options', { code, device_name: deviceName });
  }

  linkVerify(challengeId: string, credential: Json) {
    return this.request<LinkVerified>('POST', '/auth/link/verify', {
      challenge_id: challengeId,
      credential,
    });
  }

  // Native passkey hand-offs (#263, ADR 0023): the page in the browser sheet,
  // authorised only by the one-time token from the URL fragment.
  handoffView(token: string) {
    return this.request<HandoffView>('POST', '/auth/handoff/view', { token });
  }

  handoffOptions(token: string) {
    return this.request<Ceremony & { payload?: Json | null }>('POST', '/auth/handoff/options', {
      token,
    });
  }

  handoffVerify(token: string, challengeId: string, credential: Json) {
    return this.request<{ result_code: string }>('POST', '/auth/handoff/verify', {
      token,
      challenge_id: challengeId,
      credential,
    });
  }

  /** The link's passkey step for a native app: binds the pending link to the
   * app's key (``jkt``); returns only the result code. */
  handoffLinkVerify(challengeId: string, credential: Json, jkt: string, verifierHash: string) {
    return this.request<{ result_code: string }>('POST', '/auth/handoff/link/verify', {
      challenge_id: challengeId,
      credential,
      jkt,
      verifier_hash: verifierHash,
    });
  }

  /** The new device asks whether the owner confirmed it: a session (200),
   * still waiting (202) or ended (410, thrown as an ApiError). */
  linkClaim(linkId: string, keep = false) {
    return this.request<IssuedSession | { status: 'waiting' }>('POST', '/auth/link/claim', {
      link_id: linkId,
      keep,
    });
  }

  addDeviceOptions(deviceName: string) {
    return this.request<Ceremony>('POST', '/auth/devices/options', { device_name: deviceName });
  }

  addDeviceVerify(challengeId: string, credential: Json) {
    return this.request<Device>('POST', '/auth/devices/verify', {
      challenge_id: challengeId,
      credential,
    });
  }

  // Web push for this device (#32)
  /** This device's push config. Opening the app reads it twice a moment
   * apart (renewal, and Settings), so a read from the last few seconds is
   * reused unless `fresh` (#384). A `/push` write through this client drops it. */
  pushConfig({ fresh = false }: { fresh?: boolean } = {}): Promise<PushConfig> {
    const key = this.token ?? '';
    const recent = this.recentPushConfig;
    if (!fresh && recent && recent.key === key && Date.now() - recent.at < PUSH_CONFIG_REUSE_MS) {
      return recent.value;
    }
    const value = this.request<PushConfig>('GET', '/push/config');
    const entry = { key, at: Date.now(), value };
    this.recentPushConfig = entry;
    value.catch(() => {
      if (this.recentPushConfig === entry) this.recentPushConfig = null;
    });
    return value;
  }

  putPushSubscription(sub: { endpoint: string; keys: { p256dh: string; auth: string } }) {
    return this.request<void>('PUT', '/push/subscription', sub);
  }

  deletePushSubscription() {
    return this.request<void>('DELETE', '/push/subscription');
  }

  pushTest() {
    return this.request<PushTestResult>('POST', '/push/test');
  }

  // Chat (main thread) and task threads
  chatMessages(cursor?: string | null) {
    return this.request<Page<Message>>('GET', `/chat/messages${qs({ cursor })}`);
  }

  sendChat(body: string) {
    return this.request<Posted>('POST', '/chat/messages', { body });
  }

  // Tasks
  tasks(opts: { status?: TaskStatus; cursor?: string | null } = {}) {
    return this.request<Page<Task>>('GET', `/tasks${qs(opts)}`);
  }

  createTask(title: string) {
    return this.request<Task>('POST', '/tasks', { title });
  }

  task(id: string) {
    return this.request<Task>('GET', `/tasks/${encodeURIComponent(id)}`);
  }

  /** The owner's Daily thread (checklist, briefs, nudges), or null before
   * the first one is built (Phase 12 slice 4). */
  dailyTask() {
    return this.request<Task | null>('GET', '/tasks/daily');
  }

  updateTask(id: string, status: TaskStatus) {
    return this.request<Task>('PATCH', `/tasks/${encodeURIComponent(id)}`, { status });
  }

  taskMessages(id: string, cursor?: string | null) {
    return this.request<Page<Message>>(
      'GET',
      `/tasks/${encodeURIComponent(id)}/messages${qs({ cursor })}`,
    );
  }

  // Quick capture (#54)
  capture(body: string) {
    return this.request<Capture>('POST', '/captures', { body });
  }

  sendTaskMessage(id: string, body: string) {
    return this.request<Posted>('POST', `/tasks/${encodeURIComponent(id)}/messages`, { body });
  }

  // Approvals (read-only until the executor exists), decisions, calendar, activity
  /** Tab badge counts (#390). Read-only: unlike `approvals()`, marks nothing seen. */
  badges() {
    return this.request<{ approvals_waiting: number }>('GET', '/badges');
  }

  approvals(opts: { status?: ApprovalStatus; cursor?: string | null } = {}) {
    return this.request<Page<Approval>>('GET', `/approvals${qs(opts)}`);
  }

  approval(id: string) {
    return this.request<Approval>('GET', `/approvals/${encodeURIComponent(id)}`);
  }

  decisions(cursor?: string | null) {
    return this.request<Page<Decision>>('GET', `/decisions${qs({ cursor })}`);
  }

  decision(id: string) {
    return this.request<Decision>('GET', `/decisions/${encodeURIComponent(id)}`);
  }

  calendarEvents(start: Date, end: Date) {
    return this.request<CalendarEvent[]>(
      'GET',
      `/calendar/events${qs({ start: start.toISOString(), end: end.toISOString() })}`,
    );
  }

  activity(beforeSeq?: number | null) {
    return this.request<ActivityPage>(
      'GET',
      `/activity${qs({ before_seq: beforeSeq == null ? null : String(beforeSeq) })}`,
    );
  }

  // Commitments (#52)
  /** ``due_by``: YYYY-MM-DD; only those due on or before it (Today). */
  commitments(opts: { status?: CommitmentStatus; due_by?: string; cursor?: string | null } = {}) {
    return this.request<Page<Commitment>>('GET', `/commitments${qs(opts)}`);
  }

  editCommitment(id: string, patch: CommitmentPatch) {
    return this.request<Commitment>('PATCH', `/commitments/${encodeURIComponent(id)}`, patch);
  }

  moveCommitment(id: string, action: CommitmentMove) {
    return this.request<Commitment>('POST', `/commitments/${encodeURIComponent(id)}/${action}`);
  }

  // Drafts (#138): read, edit, discard. Nothing sends or posts a draft.
  drafts(cursor?: string | null) {
    return this.request<Page<Draft>>('GET', `/drafts${qs({ cursor })}`);
  }

  editDraft(id: string, patch: { title?: string; body?: string }) {
    return this.request<Draft>('PATCH', `/drafts/${encodeURIComponent(id)}`, patch);
  }

  discardDraft(id: string) {
    return this.request<Draft>('POST', `/drafts/${encodeURIComponent(id)}/discard`);
  }

  // --- Other assistants (Phase 10, ADR 0034) ---------------------------------

  /** A one-time invite string (needs a recent passkey: step-up). */
  createInvite() {
    return this.request<{ invite: string; expires_in_seconds: number }>(
      'POST',
      '/federation/invites',
    );
  }

  /** Redeem an invite: only a proposal; nothing is sent until approved. */
  redeemInvite(invite: string, name: string | null, level: PeerLevel = 'friend') {
    return this.request<{ approval_id: string }>('POST', '/federation/pairings', {
      invite,
      name,
      level,
    });
  }

  pairings() {
    return this.request<Pairing[]>('GET', '/federation/pairings');
  }

  /** The inviter types the number the other owner read out. */
  confirmPairing(id: string, number: string, name: string | null, level: PeerLevel = 'friend') {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/pairings/${encodeURIComponent(id)}/confirm`,
      { number, name, level },
    );
  }

  peers() {
    return this.request<Peer[]>('GET', '/federation/peers');
  }

  /** Raising to partner needs a recent passkey (step-up). */
  setPeerLevel(id: string, level: PeerLevel) {
    return this.request<{ level: PeerLevel }>(
      'PATCH',
      `/federation/peers/${encodeURIComponent(id)}`,
      { level },
    );
  }

  /** Unpair at once; the peer isn't told. */
  unpair(id: string) {
    return this.request<void>('DELETE', `/federation/peers/${encodeURIComponent(id)}`);
  }

  /** Tell the peer, then unpair: a proposal. */
  unpairWithNotice(id: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/peers/${encodeURIComponent(id)}/notice`,
    );
  }

  peerMessages() {
    return this.request<PeerMessage[]>('GET', '/federation/messages');
  }

  /** Write to a paired assistant: a proposal for a passkey approval. */
  writeToPeer(id: string, text: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/peers/${encodeURIComponent(id)}/messages`,
      { text },
    );
  }

  /** Free/busy with a paired assistant (Phase 10 slice 4c). */
  peerFreeBusy(id: string) {
    return this.request<FreeBusy>('GET', `/federation/peers/${encodeURIComponent(id)}/freebusy`);
  }

  /** Propose the standing approval to answer this peer's free/busy
   * questions (busy times only). Signed in Approvals. */
  shareFreeBusy(id: string, rule: Partial<FreeBusyRule> = {}) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/peers/${encodeURIComponent(id)}/freebusy/standing`,
      rule,
    );
  }

  /** Stop answering this peer at once (no passkey). */
  stopFreeBusy(id: string) {
    return this.request<void>(
      'DELETE',
      `/federation/peers/${encodeURIComponent(id)}/freebusy/standing`,
    );
  }

  /** Ask this peer when its owner is busy: a proposal for a passkey approval. */
  askFreeBusy(id: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/peers/${encodeURIComponent(id)}/freebusy/query`,
    );
  }

  /** Meeting requests with a paired assistant, either way (slice 4d). */
  peerMeetings(id: string) {
    return this.request<Meetings>('GET', `/federation/peers/${encodeURIComponent(id)}/meetings`);
  }

  /** Propose asking this peer's owner to meet at a time free in their
   * latest busy times. Signed in Approvals; covers your own hold too. */
  proposeMeeting(id: string, start: string, end: string) {
    return this.request<{ approval_id: string; meeting_id: string }>(
      'POST',
      `/federation/peers/${encodeURIComponent(id)}/meetings`,
      { start, end },
    );
  }

  /** Propose accepting a received request: a hold on your calendar, then the reply. */
  acceptMeeting(meetingId: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/meetings/${encodeURIComponent(meetingId)}/accept`,
    );
  }

  /** Cancel a request you proposed, until it is sent. No passkey. */
  cancelMeeting(meetingId: string) {
    return this.request<void>(
      'POST',
      `/federation/meetings/${encodeURIComponent(meetingId)}/cancel`,
    );
  }

  /** Propose declining a received request: the reply only. */
  declineMeeting(meetingId: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/meetings/${encodeURIComponent(meetingId)}/decline`,
    );
  }

  // Shared lists with a Partner peer (Phase 10 slice 4e). A change is sent
  // and applied only once signed; a peer's change only by your signed apply.
  peerLists(id: string) {
    return this.request<SharedLists>('GET', `/federation/peers/${encodeURIComponent(id)}/lists`);
  }

  /** Start a list to share with this Partner peer. Nothing is sent yet. */
  newList(id: string, name: string) {
    return this.request<SharedList>('POST', `/federation/peers/${encodeURIComponent(id)}/lists`, {
      name,
    });
  }

  /** Propose a change to a shared list (signed in Approvals). */
  changeList(listId: string, ops: ListOpIn[]) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/lists/${encodeURIComponent(listId)}/changes`,
      { ops },
    );
  }

  /** Propose applying a change the peer sent (signed in Approvals). */
  applyListChange(changeId: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/list-changes/${encodeURIComponent(changeId)}/apply`,
    );
  }

  /** Propose sending a failed change again, unchanged (same lines). */
  sendListAgain(approvalId: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/federation/list-retries/${encodeURIComponent(approvalId)}/again`,
    );
  }

  /** Decline a change the peer sent. No passkey; the peer isn't told. */
  declineListChange(changeId: string) {
    return this.request<void>(
      'POST',
      `/federation/list-changes/${encodeURIComponent(changeId)}/decline`,
    );
  }

  // Engineering items (Phase 7, #212, #214): read, discard, and propose
  // filing (an approval card; the executor files only after a passkey).
  engineeringItems(cursor?: string | null, status: 'draft' | 'filed' = 'draft') {
    return this.request<Page<EngineeringItem>>('GET', `/engineering${qs({ cursor, status })}`);
  }

  fileEngineeringItem(id: string) {
    return this.request<{ approval_id: string }>(
      'POST',
      `/engineering/${encodeURIComponent(id)}/file`,
    );
  }

  githubStatus() {
    return this.request<GitHubStatus>('GET', '/engineering/github/status');
  }

  discardEngineeringItem(id: string) {
    return this.request<EngineeringItem>(
      'POST',
      `/engineering/${encodeURIComponent(id)}/discard`,
    );
  }

  // People cards (#53)
  people(cursor?: string | null) {
    return this.request<Page<Person>>('GET', `/people${qs({ cursor })}`);
  }

  personCard(id: string) {
    return this.request<PersonCard>('GET', `/people/${encodeURIComponent(id)}`);
  }

  addPerson(name: string) {
    return this.request<Person>('POST', '/people', { name });
  }

  renamePerson(id: string, name: string) {
    return this.request<Person>('PATCH', `/people/${encodeURIComponent(id)}`, { name });
  }

  deletePerson(id: string) {
    return this.request<void>('DELETE', `/people/${encodeURIComponent(id)}`);
  }

  /** Needs a recent passkey check (step-up). */
  forgetPerson(id: string) {
    return this.request<{
      facts_deleted: number;
      commitments_blanked: number;
      held_dismissed: number;
      scopes_updated: number;
    }>(
      'POST',
      `/people/${encodeURIComponent(id)}/forget`,
    );
  }

  editFact(id: string, text: string) {
    return this.request<Fact>('PATCH', `/facts/${encodeURIComponent(id)}`, { text });
  }

  moveFact(id: string, action: 'accept' | 'dismiss') {
    return this.request<Fact>('POST', `/facts/${encodeURIComponent(id)}/${action}`);
  }

  // A task's stored suggestions, to accept from its thread (#74)
  taskSuggestions(taskId: string) {
    return this.request<TaskSuggestions>(
      'GET',
      `/tasks/${encodeURIComponent(taskId)}/suggestions`,
    );
  }

  // The state of the task's latest turn (#361)
  taskTurn(taskId: string) {
    return this.request<TaskTurn>('GET', `/tasks/${encodeURIComponent(taskId)}/turn`);
  }

  /** The paused plan waiting for "Go ahead", or null (#419). */
  taskConfirmation(taskId: string) {
    return this.request<PlanConfirmation | null>('GET', `/tasks/${encodeURIComponent(taskId)}/confirmation`);
  }

  /** Go ahead: single-use, for this turn only; the server re-checks it. */
  confirmPlan(taskId: string, confirmationId: string) {
    return this.request<{ status: string }>(
      'POST',
      `/tasks/${encodeURIComponent(taskId)}/confirm/${encodeURIComponent(confirmationId)}`,
    );
  }

  // Held-back scope items (#58)
  heldItems(taskId: string) {
    return this.request<HeldItem[]>('GET', `/tasks/${encodeURIComponent(taskId)}/held`);
  }

  decideHeld(id: string, action: 'release' | 'dismiss') {
    return this.request<unknown>('POST', `/held/${encodeURIComponent(id)}/${action}`);
  }

  // Emergency calls (Phase 8, ADR 0038; #221). Every call is placed by the
  // executor after a passkey approval; these routes only propose.
  emergency() {
    return this.request<EmergencyState>('GET', '/emergency');
  }

  setEmergencyNumber(number: string) {
    return this.request<{ approval_id: string }>('PUT', '/emergency/number', { number });
  }

  verifyEmergencyNumber(code: string) {
    return this.request<void>('POST', '/emergency/number/verify', { code });
  }

  proposeStandingCall() {
    return this.request<{ approval_id: string }>('POST', '/emergency/standing');
  }

  withdrawStandingCall() {
    return this.request<void>('DELETE', '/emergency/standing');
  }

  proposeTestCall() {
    return this.request<{ approval_id: string }>('POST', '/emergency/test-call');
  }

  // Security report (#146): read-only, plus marking a finding as seen.
  securityReport() {
    return this.request<SecurityReport>('GET', '/security/report');
  }

  acknowledgeFinding(seq: number) {
    return this.request<void>('POST', `/security/findings/${encodeURIComponent(String(seq))}/ack`);
  }

  // Model spend (#49)
  spend() {
    return this.request<Spend>('GET', '/llm/spend');
  }

  startVerifierEval() {
    return this.request<EvalRun>('POST', '/verifications/eval');
  }

  /** Whether to show the verifier eval at all: staging with developer
   * tools on only (#378). */
  verifierEvalAvailable() {
    return this.request<{ available: boolean }>('GET', '/verifications/eval/available');
  }

  latestVerifierEval() {
    return this.request<EvalRun | null>('GET', '/verifications/eval/latest');
  }

  updateTimeZone(timeZone: string) {
    return this.request<UserSettings>('PATCH', '/settings', { time_zone: timeZone });
  }
}

/** Build a query string from defined, non-empty values. */
export function qs(params: Record<string, string | null | undefined>): string {
  const parts = Object.entries(params)
    .filter((e): e is [string, string] => typeof e[1] === 'string' && e[1] !== '')
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`);
  return parts.length ? `?${parts.join('&')}` : '';
}

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export type TaskStatus = 'open' | 'done' | 'cancelled';
export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'expired';

export type PeerLevel = 'friend' | 'partner';

/** A pairing in progress. ``name`` is the other side's own choice:
 * untrusted, shown only in quotes. */
export interface Pairing {
  id: string;
  fingerprint: string;
  name: string | null;
  role: 'inviter' | 'redeemer' | null;
  /** Redeemer side: read this to the inviter's owner. */
  number: string | null;
  ready_to_confirm: boolean;
  expires_at: string | null;
}

export interface Peer {
  id: string;
  fingerprint: string;
  name: string | null;
  level: PeerLevel;
}

/** A message from another assistant. ``text`` is untrusted (rule 7). */
export interface PeerMessage {
  id: string;
  peer_id: string;
  peer_name: string | null;
  sent_at: string;
  received_at: string;
  words: number;
  text: string;
  untrusted: true;
}

/** What the owner shares with one peer: days ahead, the owner's hours
 * (minutes from local midnight) and the daily cap. */
export interface FreeBusyRule {
  days: number;
  day_start: number;
  day_end: number;
  max_per_day: number;
}

/** Free/busy with one paired assistant (Phase 10 slice 4c). ``latest`` is
 * the peer's newest answer: busy times only, with its source. */
export interface FreeBusy {
  standing: (FreeBusyRule & { approval_id: string; status: 'pending' | 'approved' }) | null;
  answered_today: number;
  refused_today: number;
  latest: {
    id: string;
    ref: string;
    received_at: string;
    start: string;
    end: string;
    busy: [string, string][];
  } | null;
}

/** A meeting request with a paired assistant (Phase 10 slice 4d). `ref` is
 * your request approval (sent) or the request as it arrived (received). */
export interface Meeting {
  id: string;
  role: 'sent' | 'received';
  status:
    | 'open'
    | 'answering'
    | 'accepted'
    | 'declined'
    | 'cancelled'
    | 'holding'
    | 'held'
    | 'failed';
  reason: string | null;
  start: string;
  end: string;
  created_at: string;
  replied_at: string | null;
  ref: string;
  approval_status: string | null;
  sent: boolean;
  can_answer: boolean;
}

export interface Meetings {
  meetings: Meeting[];
}

/** A line of a shared list (Phase 10 slice 4e). `ref` is the approval that
 * added it, or the peer's change it came in (`peer_message:`, their text). */
export interface SharedListItem {
  item_id: string;
  text: string;
  done: boolean;
  ref: string;
}

export interface SharedList {
  id: string;
  list_id: string;
  name: string;
  origin: 'mine' | 'theirs';
  items: SharedListItem[];
}

export interface ListOp {
  op: 'add' | 'done' | 'remove';
  item: string;
  text?: string | null;
  done?: boolean | null;
  /** For a tick or removal: the line on your copy it affects (null: not there). */
  line?: string | null;
}

export type ListOpIn =
  | { op: 'add'; text: string }
  | { op: 'done'; item: string; done: boolean }
  | { op: 'remove'; item: string };

/** A change the peer sent: shown as data, applied only by your signed apply. */
export interface ListChange {
  id: string;
  list_id: string;
  name: string;
  ops: ListOp[];
  status: 'open' | 'applying' | 'applied' | 'declined' | 'failed';
  reason: string | null;
  /** Once applied: lines that didn't match your copy (the copies may differ). */
  skipped: number | null;
  created_at: string;
  ref: string;
  approval_status: string | null;
  can_apply: boolean;
}

/** A change you signed that failed (their assistant may have it already) or
 * that their assistant refused (it doesn't have it). */
export interface UnsentListChange {
  approval_id: string;
  list_id: string;
  name: string;
  ops: ListOp[];
  error: string | null;
  /** Their assistant answered and refused it, so it doesn't have it. */
  refused: boolean;
}

export interface SharedLists {
  lists: SharedList[];
  changes: ListChange[];
  unsent: UnsentListChange[];
}

/** An Engineering department item (Phase 7, #212): a GitHub issue draft and,
 * unless it touches a protected part of the assistant, a Claude Code prompt
 * the owner copies and runs themselves. */
export interface EngineeringItem {
  id: string;
  task_id: string | null;
  message_id: string | null;
  kind: 'fix' | 'feature';
  title: string;
  issue_body: string;
  /** Null when owner_only: no ready-to-run prompt is made for those. */
  prompt: string | null;
  owner_only: boolean;
  labels: string[];
  status: 'draft' | 'filed' | 'discarded';
  created_at: string;
  updated_at: string;
  /** The filed issue, once its approval ran (ADR 0040). */
  issue_number?: number | null;
  issue_url?: string | null;
}

/** GitHub filing set-up, as Settings sees it: never the token. */
export interface GitHubStatus {
  configured: boolean;
  repo: string | null;
  /** The caller is the instance operator (owner decision D1). */
  can_file: boolean;
}

export interface Task {
  id: string;
  title: string;
  status: TaskStatus;
  /** Which CEO works the task (#132). Older servers leave it out. */
  ceo?: 'personal' | 'business' | 'engineering';
  created_at: string;
  updated_at: string;
}

export type DraftKind = 'post' | 'email' | 'article' | 'page_copy' | 'outline';

/** A Marketing & Content draft (#138). It stays in the app: there is no
 * send, post, publish or schedule call for it anywhere. */
export interface Draft {
  id: string;
  task_id: string | null;
  message_id: string | null;
  kind: DraftKind;
  title: string;
  audience: string;
  channel: string;
  body: string;
  status: 'draft' | 'discarded';
  /** Changed by the owner after its facts were verified. */
  edited: boolean;
  created_at: string;
  updated_at: string;
}

export interface Capture {
  id: string;
  body: string;
  task_id: string | null;
  message_id: string | null;
  created_at: string;
}

export interface Message {
  id: string;
  task_id: string | null;
  role: 'user' | 'assistant' | 'system';
  body: string;
  created_at: string;
  /** How the verification desk checked this result (#56), if it did. */
  verification?: Verification | null;
  /** The task this owner message started (routing, #50). */
  started_task?: string | null;
}

export interface SourceLink {
  ref: string;
  kind: string | null;
  /** App path, or null when the source can't be shown. */
  link: string | null;
  created_at: string | null;
}

export interface Verification {
  stakes: 'low' | 'routine' | 'high';
  passed: boolean;
  confidence: 'low' | 'medium' | 'high';
  levels: { level: string; passed: boolean; problems: string[]; flags: string[] }[];
  claims: { ref: string; sources: SourceLink[] }[];
}

export type CommitmentStatus = 'suggested' | 'open' | 'done' | 'dismissed';
export type CommitmentDirection = 'by_me' | 'to_me' | 'self';

export interface Commitment {
  id: string;
  who: string;
  what: string;
  due: string | null;
  /** ``self``: a reminder for you; ``who`` is who it's about, or empty (#74). */
  direction: CommitmentDirection;
  status: CommitmentStatus;
  source_ref: string;
  source: SourceLink | null;
  possible_duplicate_of: string | null;
  person_id: string | null;
  task_id: string | null;
  created_at: string;
  completed_at: string | null;
}

/** The status moves on a commitment; reopen takes a done one back to open (#366). */
export type CommitmentMove = 'accept' | 'complete' | 'reopen' | 'dismiss';

export interface CommitmentPatch {
  who?: string;
  what?: string;
  due?: string | null;
  direction?: CommitmentDirection;
}

export interface Person {
  id: string;
  name: string;
  status: 'suggested' | 'known';
  created_at: string;
}

export interface Fact {
  id: string;
  person_id: string;
  kind: 'want' | 'date';
  text: string;
  month: number | null;
  day: number | null;
  year: number | null;
  status: 'suggested' | 'accepted' | 'dismissed';
  source: SourceLink | null;
  possible_duplicate_of: string | null;
}

/** What a task suggested, in any status (#74). */
export interface TaskSuggestions {
  commitments: Commitment[];
  facts: (Fact & { person_name: string })[];
}

/**
 * Where a task's latest turn stands (#361), from the run itself: done means
 * it ended with its answer; stopped or failed carry the note that ended it.
 */
export interface TaskTurn {
  state: 'working' | 'done' | 'stopped' | 'failed';
  note: string | null;
}

export interface PersonCard {
  person: Person;
  facts: Fact[];
  commitments: Commitment[];
}

export interface HeldItem {
  id: string;
  task_id: string;
  kind: string;
  reason: 'kind_not_in_scope' | 'person_not_in_scope';
  status: 'held' | 'released' | 'dismissed';
  text: string;
  who: string;
  due: string;
  sources: SourceLink[];
}

export interface SpendPeriod {
  start: string;
  spent_usd: string;
  limit_usd: string;
  remaining_usd: string;
}

/** One Guardian finding (#143): a fixed kind and severity, counts only. */
export interface SecurityFinding {
  seq: number;
  ts: string;
  kind: string;
  severity: 'info' | 'warning' | 'critical' | string;
  count: number;
  acknowledged: boolean;
}

/** The owner's emergency-call state (#221). The number is never sent in full. */
export interface EmergencyState {
  number_set: boolean;
  number_verified: boolean;
  /** The last two digits, to recognise the number. */
  number_ending: string | null;
  standing_status: 'pending' | 'approved' | null;
  standing_approval_id: string | null;
  /** A verification call waiting for the owner's approval. */
  verify_approval_id: string | null;
  /** A test call waiting for the owner's approval. */
  test_approval_id: string | null;
  /** When the next test call may be asked for; null: now. */
  test_available_at: string | null;
  provider_configured: boolean;
  /** Phone calls turned on (off by default, owner decision 2026-12-06). */
  calls_enabled: boolean;
  calls: EmergencyCallRecord[];
}

/** One call: when, and how it ended. No number. */
export interface EmergencyCallRecord {
  created_at: string;
  status: 'queued' | 'calling' | 'placed' | 'refused' | 'failed';
  reason: string | null;
}

/** The owner's security report (#146). */
export interface SecurityReport {
  findings: SecurityFinding[];
  open_findings: number;
  active_devices: number;
  active_sessions: number;
  recovery_codes_left: number;
  audit_log_ok: boolean;
  audit_entries: number;
  kill_switch: boolean;
  /** This server's latest daily self-audit; only the account that set it up sees it. */
  self_audit: SelfAuditSummary | null;
  spent_today_usd: string;
  daily_limit_usd: string;
  spent_this_month_usd: string;
  monthly_limit_usd: string;
  /** The last backup cycle (#150); only the account that set the server up sees it. */
  backup: BackupSummary | null;
}

/** Times and fixed codes from the laptop's backup cycle (#150). */
export interface BackupSummary {
  readable: boolean;
  last_attempt: string | null;
  ok: boolean | null;
  error: string | null;
  last_success: string | null;
  offsite: 'off' | 'ok' | 'failed' | string | null;
  last_offsite_success: string | null;
  kept: number | null;
  stale: boolean;
}

/** Counts and fixed check names from the daily self-audit (#140). */
export interface SelfAuditSummary {
  ts: string;
  passed: number;
  warned: number;
  failed: number;
  skipped: number;
  failed_checks: string[];
  warned_checks: string[];
}

export interface Spend {
  day: SpendPeriod;
  month: SpendPeriod;
}

export interface Posted {
  messages: Message[];
}

export interface Approval {
  id: string;
  task_id: string | null;
  action: string;
  target: string;
  summary: string;
  risk: 'low' | 'medium' | 'high';
  status: ApprovalStatus;
  created_at: string;
  expires_at: string | null;
  decided_at: string | null;
  /** The exact request the executor would send (ADR 0022): the diff to approve. */
  payload?: Record<string, unknown> | null;
  source_ref?: string | null;
  exec_status?: 'none' | 'executing' | 'executed' | 'failed' | 'refused';
  exec_error?: string | null;
  /** False for record-only approvals made before signed approvals. */
  executable?: boolean;
  /** "standing" (ADR 0038) never goes to the executor. */
  mode?: 'once' | 'standing';
  /** The verifier result of the proposal that made it (Phase 12 D4); null
   * when it wasn't verified. Shown, never signed. */
  verification?: Verification | null;
}

/** A page the executor fetched (ADR 0028). Its text is untrusted and is
 * never sent to the app. */
export interface WebPage {
  id: string;
  position: number;
  url: string;
  status: 'fetched' | 'failed' | 'purged';
  error: string | null;
  content_type: 'html' | 'text' | null;
  chars: number;
  flags: string[];
  fetched_at: string;
}

export interface Decision {
  id: string;
  title: string;
  reasoning: string;
  source_ref: string | null;
  approval_id: string | null;
  created_at: string;
}

export interface CalendarEvent {
  id: string;
  title: string;
  starts_at: string;
  ends_at: string;
  location: string | null;
  status: 'proposed' | 'confirmed' | 'cancelled';
  source_ref: string | null;
}

export interface ActivityEntry {
  seq: number;
  ts: string;
  actor: string;
  action: string;
  target: string;
  details: Record<string, unknown>;
}

export interface ActivityPage {
  items: ActivityEntry[];
  next_cursor: number | null;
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

export interface PushConfig {
  /** VAPID public key; null when push isn't configured on the server. */
  public_key: string | null;
  subscribed: boolean;
  /** SHA-256 (hex) of the endpoint the server holds for this device. */
  endpoint_sha256?: string | null;
  /** When the push service last accepted a notification for this device. */
  last_delivered_at?: string | null;
  /** The last attempt for this device failed. */
  failing?: boolean;
}

export interface PushTestResult {
  sent: number;
  failed: number;
  removed: number;
  /** What happened for the device that asked. */
  this_device?: 'sent' | 'failed' | 'removed' | 'none';
}
