import {
  ApiClient,
  ApiError,
  CLOCK_MESSAGE,
  ClockSkewError,
  PUSH_CONFIG_REUSE_MS,
  RequestTimeoutError,
  StepUpRequiredError,
  UnauthorizedError,
  withStepUp,
} from '@/api/client';

function reply(status: number, body?: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: `status ${status}`,
    json: async () => {
      if (body === undefined) throw new Error('no body');
      return body;
    },
  } as Response;
}

function setup(responses: Response[], token: string | null = 'jvs_test') {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetch = jest.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const next = responses.shift();
    if (!next) throw new Error('unexpected request');
    return next;
  });
  const api = new ApiClient({ baseUrl: 'https://core.test/', token, fetch });
  return { api, calls };
}

const headers = (init?: RequestInit) => (init?.headers ?? {}) as Record<string, string>;

describe('ApiClient', () => {
  it('lists the Inbox with GET /email and the cursor (#391)', async () => {
    const { api, calls } = setup([reply(200, { items: [], next_cursor: null })]);
    await api.emails('c1');
    expect(calls[0]?.url).toBe('https://core.test/email?cursor=c1');
    expect(calls[0]?.init?.method).toBe('GET');
  });

  it('sends the bearer token and parses JSON', async () => {
    const me = { user_id: 'u', display_name: 'G', assistant_name: 'Friday', device_id: 'd' };
    const { api, calls } = setup([reply(200, me)]);
    await expect(api.me()).resolves.toEqual(me);
    expect(calls[0]?.url).toBe('https://core.test/auth/me');
    expect(headers(calls[0]?.init).Authorization).toBe('Bearer jvs_test');
  });

  it('omits Authorization when signed out', async () => {
    const { api, calls } = setup([reply(200, { challenge_id: 'c', options: {} })], null);
    await api.loginOptions();
    expect(headers(calls[0]?.init).Authorization).toBeUndefined();
  });

  it('maps 401 and step-up 403 to typed errors', async () => {
    const { api } = setup([
      reply(401, { detail: 'unauthorized' }),
      reply(403, { detail: 'step_up_required' }),
      reply(403, { detail: 'forbidden' }),
      reply(500),
    ]);
    await expect(api.me()).rejects.toBeInstanceOf(UnauthorizedError);
    await expect(api.devices()).rejects.toBeInstanceOf(StepUpRequiredError);
    const plain = await api.settings().catch((e: unknown) => e);
    expect(plain).toBeInstanceOf(ApiError);
    expect(plain).not.toBeInstanceOf(StepUpRequiredError);
    await expect(api.me()).rejects.toMatchObject({ status: 500, detail: 'status 500' });
  });

  it('returns undefined for 204', async () => {
    const { api } = setup([reply(204)]);
    await expect(api.logout()).resolves.toBeUndefined();
  });

  it('sends the bootstrap token only on registration calls', async () => {
    const { api, calls } = setup([
      reply(200, { challenge_id: 'c', options: {} }),
      reply(200, { token: 't', expires_at: 'x', user_id: 'u', device_id: 'd' }),
      reply(200, { challenge_id: 'c2', options: {} }),
    ]);
    await api.registerOptions('boot', 'G', 'Laptop');
    await api.registerVerify('boot', 'c', { id: 'x' });
    await api.loginOptions();
    expect(headers(calls[0]?.init)['X-Bootstrap-Token']).toBe('boot');
    expect(headers(calls[1]?.init)['X-Bootstrap-Token']).toBe('boot');
    expect(headers(calls[2]?.init)['X-Bootstrap-Token']).toBeUndefined();
    expect(JSON.parse(calls[0]?.init?.body as string)).toEqual({
      display_name: 'G',
      device_name: 'Laptop',
    });
  });
});

describe('withStepUp', () => {
  it('steps up then retries exactly once', async () => {
    const action = jest
      .fn<Promise<string>, []>()
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce('done');
    const stepUp = jest.fn(async () => undefined);
    await expect(withStepUp(action, stepUp)).resolves.toBe('done');
    expect(stepUp).toHaveBeenCalledTimes(1);
    expect(action).toHaveBeenCalledTimes(2);
  });

  it('does not loop when step-up is still required', async () => {
    const err = new StepUpRequiredError(403, 'step_up_required');
    const action = jest.fn(async () => {
      throw err;
    });
    await expect(withStepUp(action, async () => undefined)).rejects.toBe(err);
    expect(action).toHaveBeenCalledTimes(2);
  });

  it('passes other errors through without stepping up', async () => {
    const stepUp = jest.fn(async () => undefined);
    await expect(
      withStepUp(async () => {
        throw new UnauthorizedError(401, 'unauthorized');
      }, stepUp),
    ).rejects.toBeInstanceOf(UnauthorizedError);
    expect(stepUp).not.toHaveBeenCalled();
  });
});

describe('device clock off (#113)', () => {
  function clock401(serverSeconds?: number): Response {
    const r = reply(401, { detail: 'proof_clock' });
    const h = new Map<string, string>();
    if (serverSeconds !== undefined) h.set('server-time', String(serverSeconds));
    return { ...r, headers: { get: (k: string) => h.get(k.toLowerCase()) ?? null } } as Response;
  }

  function withProver(responses: Response[]) {
    const synced: number[] = [];
    const prover = {
      proof: jest.fn(async () => `proof-${synced.length}`),
      rotate: async () => undefined,
      forget: async () => undefined,
      syncClock: (s: number) => void synced.push(s),
    };
    const fetch = jest.fn(async () => {
      const next = responses.shift();
      if (!next) throw new Error('unexpected request');
      return next;
    });
    const api = new ApiClient({ baseUrl: 'https://core.test/', token: 'jvs_t', fetch, prover });
    return { api, fetch, synced, prover };
  }

  it('re-signs on the server time and retries once', async () => {
    const me = { user_id: 'u', display_name: 'G', assistant_name: 'A', device_id: 'd' };
    const { api, fetch, synced } = withProver([clock401(1_800_000_061), reply(200, me)]);
    await expect(api.me()).resolves.toEqual(me);
    expect(synced).toEqual([1_800_000_061]);
    expect(fetch).toHaveBeenCalledTimes(2);
    const second = (fetch.mock.calls[1] as unknown as [string, RequestInit])[1];
    expect(headers(second).DPoP).toBe('proof-1');
  });

  it('gives up after one retry with a clock error, not a sign-out', async () => {
    const { api, fetch } = withProver([clock401(1_800_000_000), clock401(1_800_000_000)]);
    const err = await api.me().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ClockSkewError);
    expect(err).not.toBeInstanceOf(UnauthorizedError);
    expect((err as Error).message).toBe(CLOCK_MESSAGE);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it('does not retry without the server time', async () => {
    const { api, fetch } = withProver([clock401()]);
    await expect(api.me()).rejects.toBeInstanceOf(ClockSkewError);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('a plain 401 is still a sign-out', async () => {
    const { api, fetch, synced } = withProver([reply(401, { detail: 'unauthorized' })]);
    await expect(api.me()).rejects.toBeInstanceOf(UnauthorizedError);
    expect(synced).toEqual([]);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('a request given up on by its signal is a timeout, not "unreachable"', async () => {
    const fetch = jest.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new Error('aborted')));
        }),
    );
    const api = new ApiClient({ baseUrl: 'https://core.test/', token: 'jvs_t', fetch });
    const controller = new AbortController();
    const pending = api.googleCallback('c', 's', controller.signal);
    controller.abort();
    await expect(pending).rejects.toBeInstanceOf(RequestTimeoutError);
    expect(fetch.mock.calls[0]?.[1]?.signal).toBe(controller.signal);
  });

  it('an abort while the body is read is a timeout too', async () => {
    const controller = new AbortController();
    const fetch = jest.fn(async () => ({
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => {
        controller.abort();
        throw Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
      },
    }));
    const api = new ApiClient({ baseUrl: 'https://core.test/', token: 'jvs_t', fetch: fetch as never });
    await expect(api.googleCallback('c', 's', controller.signal)).rejects.toBeInstanceOf(RequestTimeoutError);
  });
});

describe('shared reads (#384)', () => {
  const CONFIG = { public_key: 'k', subscribed: true, endpoint_sha256: null };

  it('two identical GETs in flight at once share one request', async () => {
    const { api, calls } = setup([reply(200, [])]);
    const [a, b] = await Promise.all([api.devices(), api.devices()]);
    expect(calls).toHaveLength(1);
    expect(a).toEqual([]);
    expect(b).toBe(a);
  });

  it('sends a GET again once the first has answered', async () => {
    const { api, calls } = setup([reply(200, []), reply(200, [])]);
    await api.devices();
    await api.devices();
    expect(calls).toHaveLength(2);
  });

  it('never shares writes, or reads for different sessions', async () => {
    const { api, calls } = setup([
      reply(200, { stopped: true }),
      reply(200, { stopped: true }),
      reply(200, []),
      reply(200, []),
    ]);
    await Promise.all([api.setOutbound(true), api.setOutbound(true)]);
    expect(calls).toHaveLength(2);
    const first = api.devices();
    api.setToken('jvs_other');
    await Promise.all([first, api.devices()]);
    expect(calls).toHaveLength(4);
  });

  it('never shares a GET that carries an abort signal', async () => {
    const { api, calls } = setup([reply(200, []), reply(200, [])]);
    const signal = new AbortController().signal;
    await Promise.all([
      api.request('GET', '/devices', undefined, {}, signal),
      api.request('GET', '/devices'),
    ]);
    expect(calls).toHaveLength(2);
    expect(calls[0]?.init?.signal).toBe(signal);
  });

  it('a failed GET is not shared with the next one', async () => {
    const { api, calls } = setup([reply(500), reply(200, [])]);
    await expect(api.devices()).rejects.toBeInstanceOf(ApiError);
    await expect(api.devices()).resolves.toEqual([]);
    expect(calls).toHaveLength(2);
  });

  it('reuses a push config read from the last few seconds, unless fresh', async () => {
    const now = jest.spyOn(Date, 'now').mockReturnValue(1_000_000);
    try {
      const { api, calls } = setup([reply(200, CONFIG), reply(200, CONFIG), reply(200, CONFIG)]);
      await api.pushConfig();
      now.mockReturnValue(1_000_000 + PUSH_CONFIG_REUSE_MS - 1);
      await expect(api.pushConfig()).resolves.toEqual(CONFIG);
      expect(calls).toHaveLength(1);
      await api.pushConfig({ fresh: true });
      expect(calls).toHaveLength(2);
      now.mockReturnValue(1_000_000 + 2 * PUSH_CONFIG_REUSE_MS);
      await api.pushConfig();
      expect(calls).toHaveLength(3);
    } finally {
      now.mockRestore();
    }
  });

  it('a push write drops the reused config; other writes keep it', async () => {
    const { api, calls } = setup([
      reply(200, CONFIG),
      reply(200, {}),
      reply(200, CONFIG),
      reply(200, CONFIG),
    ]);
    await api.pushConfig();
    await api.checkEmail();
    await api.pushConfig();
    expect(calls).toHaveLength(2);
    await api.putPushSubscription({ endpoint: 'https://push.test/x', keys: { p256dh: 'p', auth: 'a' } });
    await api.pushConfig();
    expect(calls.map((c) => c.url.replace('https://core.test', ''))).toEqual([
      '/push/config',
      '/google/check',
      '/push/subscription',
      '/push/config',
    ]);
  });

  it('a failed push config read is not reused', async () => {
    const { api, calls } = setup([reply(500), reply(200, CONFIG)]);
    await expect(api.pushConfig()).rejects.toBeInstanceOf(ApiError);
    await expect(api.pushConfig()).resolves.toEqual(CONFIG);
    expect(calls).toHaveLength(2);
  });
});
