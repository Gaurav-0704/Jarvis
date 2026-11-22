/**
 * Browser WebAuthn ceremonies. Converts between the core's JSON options
 * (py_webauthn `options_to_json`, base64url fields) and the browser's binary
 * credential API. Web only; native passkeys arrive with the native apps (Phase 9).
 */
import { fromBase64Url, toBase64Url } from './base64url';

export type Json = Record<string, unknown>;

interface DescriptorJson {
  id: string;
  type: string;
  transports?: string[];
}

function descriptors(list: unknown): PublicKeyCredentialDescriptor[] {
  if (!Array.isArray(list)) return [];
  return (list as DescriptorJson[]).map((d) => ({
    type: 'public-key' as const,
    id: fromBase64Url(d.id),
    ...(d.transports ? { transports: d.transports as AuthenticatorTransport[] } : {}),
  }));
}

/** Core registration options JSON -> `navigator.credentials.create` options. */
export function toCreationOptions(json: Json): PublicKeyCredentialCreationOptions {
  const user = json.user as { id: string; name: string; displayName: string };
  return {
    ...(json as unknown as PublicKeyCredentialCreationOptions),
    challenge: fromBase64Url(json.challenge as string),
    user: { ...user, id: fromBase64Url(user.id) },
    excludeCredentials: descriptors(json.excludeCredentials),
  };
}

/** Core authentication options JSON -> `navigator.credentials.get` options. */
export function toRequestOptions(json: Json): PublicKeyCredentialRequestOptions {
  return {
    ...(json as unknown as PublicKeyCredentialRequestOptions),
    challenge: fromBase64Url(json.challenge as string),
    allowCredentials: descriptors(json.allowCredentials),
  };
}

/** Serialise a browser credential into the JSON shape py_webauthn parses. */
export function credentialToJson(cred: PublicKeyCredential): Json {
  const r = cred.response;
  const response: Json = { clientDataJSON: toBase64Url(r.clientDataJSON) };
  if ('attestationObject' in r) {
    const att = r as AuthenticatorAttestationResponse;
    response.attestationObject = toBase64Url(att.attestationObject);
    if (typeof att.getTransports === 'function') response.transports = att.getTransports();
  } else {
    const asr = r as AuthenticatorAssertionResponse;
    response.authenticatorData = toBase64Url(asr.authenticatorData);
    response.signature = toBase64Url(asr.signature);
    if (asr.userHandle) response.userHandle = toBase64Url(asr.userHandle);
  }
  return {
    id: cred.id,
    rawId: toBase64Url(cred.rawId),
    type: cred.type,
    response,
    clientExtensionResults: cred.getClientExtensionResults(),
    ...(cred.authenticatorAttachment
      ? { authenticatorAttachment: cred.authenticatorAttachment }
      : {}),
  };
}

/** True when this runtime can run passkey ceremonies (a browser with WebAuthn). */
export function passkeysSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.PublicKeyCredential !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    !!navigator.credentials
  );
}

/** Run a registration ceremony and return the credential JSON. */
export async function createPasskey(options: Json): Promise<Json> {
  const cred = await navigator.credentials.create({ publicKey: toCreationOptions(options) });
  if (!cred) throw new Error('Passkey creation was cancelled.');
  return credentialToJson(cred as PublicKeyCredential);
}

/** Run an authentication ceremony and return the credential JSON. */
export async function getPasskey(options: Json): Promise<Json> {
  const cred = await navigator.credentials.get({ publicKey: toRequestOptions(options) });
  if (!cred) throw new Error('Passkey sign-in was cancelled.');
  return credentialToJson(cred as PublicKeyCredential);
}
