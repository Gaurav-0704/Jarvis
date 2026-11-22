import { fromBase64Url, toBase64Url } from '@/api/base64url';

const enc = (s: string) => new TextEncoder().encode(s);

describe('base64url', () => {
  it.each([
    ['', ''],
    ['f', 'Zg'],
    ['fo', 'Zm8'],
    ['foo', 'Zm9v'],
    ['foob', 'Zm9vYg'],
    ['fooba', 'Zm9vYmE'],
    ['foobar', 'Zm9vYmFy'],
  ])('encodes %p as RFC 4648 vector %p', (plain, expected) => {
    expect(toBase64Url(enc(plain))).toBe(expected);
    expect(fromBase64Url(expected)).toEqual(enc(plain));
  });

  it('uses the URL-safe alphabet and round-trips every byte value', () => {
    const all = Uint8Array.from({ length: 256 }, (_, i) => i);
    const text = toBase64Url(all);
    expect(text).not.toMatch(/[+/=]/);
    expect(fromBase64Url(text)).toEqual(all);
  });

  it('accepts padding and rejects invalid input', () => {
    expect(fromBase64Url('Zg==')).toEqual(enc('f'));
    expect(() => fromBase64Url('Zm9*')).toThrow('invalid base64url character');
    expect(() => fromBase64Url('Z')).toThrow('invalid base64url length');
  });
});
