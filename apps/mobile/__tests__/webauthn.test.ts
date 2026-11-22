import { toBase64Url } from '@/api/base64url';
import { credentialToJson, toCreationOptions, toRequestOptions } from '@/api/webauthn';

const bytes = (...n: number[]) => Uint8Array.from(n);

describe('WebAuthn option conversion', () => {
  it('decodes challenge, user id and excluded credentials for registration', () => {
    const opts = toCreationOptions({
      rp: { id: 'jarvis.test', name: 'Personal assistant' },
      user: { id: toBase64Url(bytes(9, 9)), name: 'owner', displayName: 'Owner' },
      challenge: toBase64Url(bytes(1, 2, 3)),
      pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
      excludeCredentials: [{ id: toBase64Url(bytes(7)), type: 'public-key', transports: ['internal'] }],
      authenticatorSelection: { residentKey: 'required', userVerification: 'required' },
    });
    expect(opts.challenge).toEqual(bytes(1, 2, 3));
    expect(opts.user.id).toEqual(bytes(9, 9));
    expect(opts.excludeCredentials?.[0]).toEqual({
      type: 'public-key',
      id: bytes(7),
      transports: ['internal'],
    });
    expect(opts.authenticatorSelection?.userVerification).toBe('required');
  });

  it('decodes challenge for authentication and defaults allowCredentials', () => {
    const opts = toRequestOptions({ challenge: toBase64Url(bytes(4, 5)), rpId: 'jarvis.test' });
    expect(opts.challenge).toEqual(bytes(4, 5));
    expect(opts.allowCredentials).toEqual([]);
    expect(opts.rpId).toBe('jarvis.test');
  });
});

describe('credentialToJson', () => {
  it('serialises an assertion with base64url fields', () => {
    const cred = {
      id: 'cred-id',
      rawId: bytes(1).buffer,
      type: 'public-key',
      authenticatorAttachment: 'platform',
      getClientExtensionResults: () => ({}),
      response: {
        clientDataJSON: bytes(2).buffer,
        authenticatorData: bytes(3).buffer,
        signature: bytes(4).buffer,
        userHandle: bytes(5).buffer,
      },
    } as unknown as PublicKeyCredential;
    expect(credentialToJson(cred)).toEqual({
      id: 'cred-id',
      rawId: 'AQ',
      type: 'public-key',
      authenticatorAttachment: 'platform',
      clientExtensionResults: {},
      response: { clientDataJSON: 'Ag', authenticatorData: 'Aw', signature: 'BA', userHandle: 'BQ' },
    });
  });

  it('serialises an attestation with transports', () => {
    const cred = {
      id: 'new',
      rawId: bytes(1).buffer,
      type: 'public-key',
      authenticatorAttachment: null,
      getClientExtensionResults: () => ({ credProps: { rk: true } }),
      response: {
        clientDataJSON: bytes(2).buffer,
        attestationObject: bytes(6).buffer,
        getTransports: () => ['internal', 'hybrid'],
      },
    } as unknown as PublicKeyCredential;
    const json = credentialToJson(cred);
    expect(json.response).toEqual({
      clientDataJSON: 'Ag',
      attestationObject: 'Bg',
      transports: ['internal', 'hybrid'],
    });
    expect(json).not.toHaveProperty('authenticatorAttachment');
  });
});
