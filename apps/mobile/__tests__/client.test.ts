import {
  ApiClient,
  ApiError,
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
