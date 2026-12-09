import { ApiError } from '@/api/client';

/**
 * Exact mirror of the core's assistant-name rule (settings_routes.py,
 * ASSISTANT_NAME_PATTERN). The core is authoritative; this only gives
 * instant feedback. Letters, digits and combining marks (needed by scripts
 * such as Devanagari) plus space . ' -; no joiners or other invisibles.
 * The same rule names a device being linked.
 */
const NAME_RULE = /^[\p{L}\p{N}](?:[\p{L}\p{M}\p{N} .'-]*[\p{L}\p{M}\p{N}])?$/u;

/**
 * Phone keyboards' "smart punctuation" (#528): curly apostrophes and
 * typographic dashes, by code point, as the plain characters the rule allows.
 * Mirrors the core's _PLAIN_PUNCTUATION. Quotes stay refused.
 */
const PLAIN_PUNCTUATION: ReadonlyMap<number, string> = new Map([
  [0x2018, "'"], // left single quotation mark
  [0x2019, "'"], // right single quotation mark (the iOS apostrophe)
  [0x201b, "'"], // single high-reversed-9 quotation mark
  [0x02bc, "'"], // modifier letter apostrophe
  [0x2010, '-'], // hyphen
  [0x2011, '-'], // non-breaking hyphen
  [0x2013, '-'], // en dash
  [0x2014, '-'], // em dash
]);

/** ``name`` with typographic apostrophes and dashes made plain (#528). */
export function plainPunctuation(name: string): string {
  return [...name].map((ch) => PLAIN_PUNCTUATION.get(ch.codePointAt(0) ?? 0) ?? ch).join('');
}

/** Shown when the server refuses a name (422) on any naming form (#528). */
export const NAME_CHARACTERS_MESSAGE =
  "This name has characters we can't use. Use letters, numbers, spaces, dots, apostrophes or hyphens (up to 64).";

/**
 * The server refused the name a request sent (a 422 from the call that
 * carries it, #528). Raised only around that call, so a 422 from a later
 * step (a stale key, a bad credential) never reads as a name problem.
 */
export class NameRefusedError extends Error {
  constructor() {
    super(NAME_CHARACTERS_MESSAGE);
    this.name = 'NameRefusedError';
  }
}

/** Await ``call``, which sends a name; its 422 becomes a NameRefusedError. */
export async function sendingName<T>(call: Promise<T>): Promise<T> {
  try {
    return await call;
  } catch (err) {
    if (err instanceof ApiError && err.status === 422) throw new NameRefusedError();
    throw err;
  }
}

export function isValidAssistantName(name: string): boolean {
  const plain = plainPunctuation(name);
  const length = [...plain].length; // code points, as the server counts
  return length >= 1 && length <= 64 && NAME_RULE.test(plain);
}
