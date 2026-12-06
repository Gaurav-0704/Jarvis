import { webcrypto } from 'node:crypto';

import { fromBase64Url } from '@/api/base64url';
import { ApiClient } from '@/api/client';
import { WebCryptoProver, htu } from '@/api/dpop';
import type { KeyStorage, Prover } from '@/api/dpop';

const subtle = webcrypto.subtle as unknown as SubtleCrypto;

function memoryStorage(): KeyStorage & { ids: (string | null)[]; keys: Map<string, CryptoKeyPair> } {
  const keys = new Map<string, CryptoKeyPair>();
  const ids: (string | null)[] = [null];
  return {
    ids,
    keys,
    loadId: () => ids[ids.length - 1] ?? null,
    saveId: (id) => {
      ids.push(id);
    },
    get: async (id) => keys.get(id) ?? null,
    put: async (id, pair) => {
      keys.set(id, pair);
    },
    delete: async (id) => {
      keys.delete(id);
    },
  };
}

function decode(part: string): Record<string, unknown> {
  return JSON.parse(new TextDecoder().decode(fromBase64Url(part))) as Record<string, unknown>;
}

async function verifySig(proof: string): Promise<boolean> {
  const [h, c, s] = proof.split('.') as [string, string, string];
  const jwk = decode(h).jwk as JsonWebKey;
  const key = await subtle.importKey('jwk', jwk, { name: 'ECDSA', namedCurve: 'P-256' }, false, [
    'verify',
  ]);
  return subtle.verify(
    { name: 'ECDSA', hash: 'SHA-256' },
    key,
    fromBase64Url(s),
    new TextEncoder().encode(`${h}.${c}`),
  );
}

describe('WebCryptoProver', () => {
  const NOW = 1_800_000_000_000;

  it('signs a proof for the method, URL, time and token', async () => {
    const prover = new WebCryptoProver(memoryStorage(), subtle, () => NOW);
    const proof = await prover.proof('get', 'https://core.test/auth/me?x=1#y', 'jvs_t');
    const [h, c] = proof.split('.') as [string, string];
    const header = decode(h);
    expect(header.typ).toBe('dpop+jwt');
    expect(header.alg).toBe('ES256');
    expect(Object.keys(header.jwk as object).sort()).toEqual(['crv', 'kty', 'x', 'y']);
    const claims = decode(c);
    expect(claims.htm).toBe('GET');
    expect(claims.htu).toBe('https://core.test/auth/me');
    expect(claims.iat).toBe(NOW / 1000);
    expect(typeof claims.jti).toBe('string');
    const digest = await subtle.digest('SHA-256', new TextEncoder().encode('jvs_t'));
    expect(claims.ath).toBe(Buffer.from(digest).toString('base64url'));
    await expect(verifySig(proof)).resolves.toBe(true);
  });

  it.each([61, -31])('signs on the server clock after a sync (%i s off, #113)', async (off) => {
    const prover = new WebCryptoProver(memoryStorage(), subtle, () => NOW);
    prover.syncClock(NOW / 1000 + off);
    const [, c] = (await prover.proof('GET', 'https://core.test/auth/me', null)).split('.') as [
      string,
      string,
    ];
    expect(decode(c).iat).toBe(NOW / 1000 + off);
  });

  it('leaves out ath without a token and never repeats a jti', async () => {
    const prover = new WebCryptoProver(memoryStorage(), subtle);
    const a = decode((await prover.proof('POST', 'https://c.test/auth/login/verify', null)).split('.')[1]!);
    const b = decode((await prover.proof('POST', 'https://c.test/auth/login/verify', null)).split('.')[1]!);
    expect(a.ath).toBeUndefined();
    expect(a.jti).not.toBe(b.jti);
  });

  it('keeps the private key non-extractable', async () => {
    const storage = memoryStorage();
    const prover = new WebCryptoProver(storage, subtle);
    await prover.rotate();
    const pair = [...storage.keys.values()][0]!;
    expect(pair.privateKey.extractable).toBe(false);
    await expect(subtle.exportKey('jwk', pair.privateKey)).rejects.toThrow();
  });

  it('rotates to a new key per sign-in and reloads the stored one', async () => {
    const storage = memoryStorage();
    const first = new WebCryptoProver(storage, subtle);
    const jwk1 = decode((await first.proof('GET', 'https://c.test/a', null)).split('.')[0]!).jwk;
    // A reload: a new prover finds the same key through the stored id.
    const reloaded = new WebCryptoProver(storage, subtle);
    const jwk2 = decode((await reloaded.proof('GET', 'https://c.test/a', null)).split('.')[0]!).jwk;
    expect(jwk2).toEqual(jwk1);
    await reloaded.rotate();
    const jwk3 = decode((await reloaded.proof('GET', 'https://c.test/a', null)).split('.')[0]!).jwk;
    expect(jwk3).not.toEqual(jwk1);
    expect(storage.keys.size).toBe(1); // the old key was deleted
  });

  it('forgets the key on sign-out', async () => {
    const storage = memoryStorage();
    const prover = new WebCryptoProver(storage, subtle);
    await prover.rotate();
    await prover.forget();
    expect(storage.keys.size).toBe(0);
    expect(storage.loadId()).toBeNull();
  });

  it('builds htu without query or fragment', () => {
    expect(htu('/auth/me?x#y', 'https://app.test/app/')).toBe('https://app.test/auth/me');
  });
});

describe('ApiClient with a prover', () => {
  function fakeProver(): Prover & { calls: unknown[][]; rotated: number } {
    const p = {
      calls: [] as unknown[][],
      rotated: 0,
      proof: async (...args: unknown[]) => {
        p.calls.push(args);
        return 'proof';
      },
      rotate: async () => {
        p.rotated += 1;
      },
      forget: async () => undefined,
    };
    return p;
  }

  it('sends DPoP authorization and a proof per request', async () => {
    const prover = fakeProver();
    const fetch = jest.fn(async () => ({
      ok: true,
      status: 200,
      statusText: 'ok',
      json: async () => ({}),
    }) as Response);
    const api = new ApiClient({ baseUrl: 'https://core.test', token: 'jvs_t', fetch, prover });
    await api.me();
    const init = (fetch.mock.calls[0] as unknown as [string, RequestInit])[1];
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe('DPoP jvs_t');
    expect(headers.DPoP).toBe('proof');
    expect(prover.calls[0]).toEqual(['GET', 'https://core.test/auth/me', 'jvs_t']);
    await api.newKey();
    expect(prover.rotated).toBe(1);
  });
});
