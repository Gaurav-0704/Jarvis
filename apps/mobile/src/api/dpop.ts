/**
 * Proof of possession for the session (#17, RFC 9449 style, ADR 0016).
 *
 * The app holds a P-256 key made with WebCrypto as non-extractable: script
 * can ask the browser to sign with it, but can never read the private key
 * out. The key lives in IndexedDB (a CryptoKey survives there without being
 * exported); its id is kept per tab next to the session token. Each sign-in
 * makes a new key, and the core binds the new session to it. Every request
 * then carries a fresh proof: method, URL, time, a unique id and the token's
 * hash, signed with that key. A token copied out of the app is useless
 * without the key.
 *
 * Web only for now. Native apps (Phase 9) need a platform key store.
 */
import { toBase64Url } from './base64url';

export interface Prover {
  /** A proof for one request. `accessToken` when it carries a session. */
  proof(method: string, url: string, accessToken: string | null): Promise<string>;
  /** Make a new key; the next sign-in binds its session to it. */
  rotate(): Promise<void>;
  /** Drop the key (sign-out). */
  forget(): Promise<void>;
  /**
   * Sign later proofs on the server's clock (#113): the core said this
   * device's clock is off and sent its time, in seconds.
   */
  syncClock?(serverSeconds: number): void;
}

/** Where key ids and keys are kept (test seam). */
export interface KeyStorage {
  loadId(): string | null;
  saveId(id: string | null): void;
  get(id: string): Promise<CryptoKeyPair | null>;
  put(id: string, pair: CryptoKeyPair): Promise<void>;
  delete(id: string): Promise<void>;
}

const ID_KEY = 'core.dpop';
/** Where the current key id is kept per tab (sessionStorage). */
export const DPOP_ID_KEY = ID_KEY;
const KEPT = 'kept-session';
const DB_NAME = 'core-dpop';
const STORE = 'keys';
const ALG = { name: 'ECDSA', namedCurve: 'P-256' } as const;

function json64(value: unknown): string {
  return toBase64Url(new TextEncoder().encode(JSON.stringify(value)));
}

function randomId(): string {
  return toBase64Url(crypto.getRandomValues(new Uint8Array(16)));
}

/** The URL as `htu`: absolute, without query or fragment. */
export function htu(url: string, base?: string): string {
  const here = (globalThis as { location?: { href?: string } }).location?.href;
  const u = new URL(url, base ?? here);
  return u.origin + u.pathname;
}

export class WebCryptoProver implements Prover {
  private pair: CryptoKeyPair | null = null;
  private jwk: { kty: string; crv: string; x: string; y: string } | null = null;
  /** Server time minus device time, in seconds (#113). */
  private offsetSeconds = 0;

  constructor(
    private readonly storage: KeyStorage,
    private readonly subtle: SubtleCrypto = crypto.subtle,
    private readonly now: () => number = () => Date.now(),
  ) {}

  private async current(): Promise<CryptoKeyPair> {
    if (this.pair) return this.pair;
    const id = this.storage.loadId();
    const stored = id ? await this.storage.get(id) : null;
    if (stored) return this.adopt(stored);
    await this.rotate();
    if (!this.pair) throw new Error('no session key');
    return this.pair;
  }

  private async adopt(pair: CryptoKeyPair): Promise<CryptoKeyPair> {
    const full = await this.subtle.exportKey('jwk', pair.publicKey);
    if (!full.kty || !full.crv || !full.x || !full.y) throw new Error('bad public key');
    this.jwk = { kty: full.kty, crv: full.crv, x: full.x, y: full.y };
    this.pair = pair;
    return pair;
  }

  async rotate(): Promise<void> {
    await this.forget();
    // extractable=false: the private key can sign but never be exported.
    const pair = await this.subtle.generateKey(ALG, false, ['sign', 'verify']);
    const id = randomId();
    try {
      await this.storage.put(id, pair);
      this.storage.saveId(id);
    } catch {
      // No IndexedDB (private mode): the key lives for this page only.
    }
    await this.adopt(pair);
  }

  async forget(): Promise<void> {
    const id = this.storage.loadId();
    this.pair = null;
    this.jwk = null;
    this.storage.saveId(null);
    if (id) await this.storage.delete(id).catch(() => undefined);
  }

  syncClock(serverSeconds: number): void {
    this.offsetSeconds = Math.round(serverSeconds - this.now() / 1000);
  }

  async proof(method: string, url: string, accessToken: string | null): Promise<string> {
    const pair = await this.current();
    const header = { typ: 'dpop+jwt', alg: 'ES256', jwk: this.jwk };
    const claims: Record<string, unknown> = {
      jti: randomId(),
      htm: method.toUpperCase(),
      htu: htu(url),
      iat: Math.floor(this.now() / 1000) + this.offsetSeconds,
    };
    if (accessToken) {
      const digest = await this.subtle.digest('SHA-256', new TextEncoder().encode(accessToken));
      claims.ath = toBase64Url(digest);
    }
    const input = `${json64(header)}.${json64(claims)}`;
    // WebCrypto ECDSA signatures are raw r||s (64 bytes), as JWS needs.
    const sig = await this.subtle.sign(
      { name: 'ECDSA', hash: 'SHA-256' },
      pair.privateKey,
      new TextEncoder().encode(input),
    );
    return `${input}.${toBase64Url(sig)}`;
  }
}

function sessionIds(): Pick<KeyStorage, 'loadId' | 'saveId'> {
  let memory: string | null = null;
  const store = (): Storage | null => {
    try {
      return typeof window === 'undefined' ? null : window.sessionStorage;
    } catch {
      return null;
    }
  };
  return {
    loadId: () => store()?.getItem(ID_KEY) ?? memory,
    saveId: (id) => {
      memory = id;
      if (id) store()?.setItem(ID_KEY, id);
      else store()?.removeItem(ID_KEY);
    },
  };
}

function idb<T>(mode: IDBTransactionMode, run: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open(DB_NAME, 1);
    open.onupgradeneeded = () => open.result.createObjectStore(STORE);
    open.onerror = () => reject(open.error ?? new Error('indexedDB'));
    open.onsuccess = () => {
      const db = open.result;
      const req = run(db.transaction(STORE, mode).objectStore(STORE));
      req.onsuccess = () => {
        resolve(req.result);
        db.close();
      };
      req.onerror = () => {
        reject(req.error ?? new Error('indexedDB'));
        db.close();
      };
    };
  });
}

/** IndexedDB for keys, sessionStorage (per tab) for the current key id. */
export function browserKeyStorage(): KeyStorage {
  return {
    ...sessionIds(),
    get: async (id) => ((await idb('readonly', (s) => s.get(id))) as CryptoKeyPair | undefined) ?? null,
    put: async (id, pair) => {
      await idb('readwrite', (s) => s.put(pair, id));
    },
    delete: async (id) => {
      await idb('readwrite', (s) => s.delete(id));
    },
  };
}

/** A kept session (ADR 0041): the token, its key's id and its expiry, kept
 * in IndexedDB next to the non-extractable key, so it survives the app being
 * closed. Useless without that key (every request needs its proof). */
export interface KeptRecord {
  token: string;
  keyId: string | null;
  expiresAt: string;
}

export interface KeptStorage {
  get(): Promise<KeptRecord | null>;
  put(record: KeptRecord): Promise<void>;
  delete(): Promise<void>;
}

/** The kept-session record in the keys database (same store, fixed key). */
export function browserKeptStorage(): KeptStorage {
  return {
    get: async () => {
      const value = (await idb('readonly', (s) => s.get(KEPT))) as KeptRecord | undefined;
      return value && typeof value.token === 'string' ? value : null;
    },
    put: async (record) => {
      await idb('readwrite', (s) => s.put(record, KEPT));
    },
    delete: async () => {
      await idb('readwrite', (s) => s.delete(KEPT));
    },
  };
}

/** The prover for this platform, or null where WebCrypto isn't available. */
export function defaultProver(): Prover | null {
  if (typeof crypto === 'undefined' || !crypto.subtle || typeof indexedDB === 'undefined') {
    return null;
  }
  return new WebCryptoProver(browserKeyStorage());
}
