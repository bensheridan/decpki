/**
 * DecPKIDevice — client-side device identity (feature 011).
 *
 * Two key mechanisms, matching the BFF's two binding modes:
 *  - "software": a non-extractable WebCrypto key (Ed25519 where supported, ECDSA
 *    P-256 fallback). Proofs are silent. Satisfies DEVICE_BINDING_MODE=required.
 *  - "webauthn": a platform-authenticator credential (Touch ID / Windows Hello).
 *    Proofs require a user gesture. Required for DEVICE_BINDING_MODE=hardware.
 *
 * The private key never leaves the device: the software key is generated
 * `extractable:false` and its CryptoKey handle is persisted in IndexedDB (the
 * handle structured-clones without exposing key material); the WebAuthn key lives
 * in the authenticator.
 */
import { startAuthentication, startRegistration } from '@simplewebauthn/browser';
import { saveDeviceKey, loadDeviceKey } from './storage.js';

export class DeviceError extends Error {
  constructor(msg) { super(msg); this.name = 'DeviceError'; }
}

const b64url = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
  return out;
}
function bytesToHex(bytes) {
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, '0')).join('');
}

export class DecPKIDevice {
  /** @param {{ bffBaseUrl: string }} opts */
  constructor({ bffBaseUrl }) {
    if (!bffBaseUrl) throw new Error('bffBaseUrl is required');
    this._base = bffBaseUrl.replace(/\/$/, '');
    this._deviceDid = null;
    this._kind = null;   // 'software' | 'webauthn'
    this._key = null;    // CryptoKey (software) or credential id string (webauthn)
    this._alg = null;    // 'ed25519' | 'es256'
  }

  get deviceDid() { return this._deviceDid; }
  get kind() { return this._kind; }

  // ── software key generation ────────────────────────────────────────────────

  static async _generateSoftwareKey() {
    // Prefer Ed25519; fall back to ECDSA P-256 (es256) where WebCrypto lacks it.
    try {
      const pair = await crypto.subtle.generateKey({ name: 'Ed25519' }, false, ['sign', 'verify']);
      const raw = await crypto.subtle.exportKey('raw', pair.publicKey);
      return { key: pair.privateKey, alg: 'ed25519', publicKeyHex: bytesToHex(raw) };
    } catch {
      const pair = await crypto.subtle.generateKey(
        { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify']);
      const raw = await crypto.subtle.exportKey('raw', pair.publicKey); // 65-byte 0x04||x||y
      return { key: pair.privateKey, alg: 'es256', publicKeyHex: bytesToHex(raw) };
    }
  }

  // ── enrolment ──────────────────────────────────────────────────────────────

  /**
   * Enroll this device. kind='software' (default) or kind='hardware'.
   * Returns { requestId, deviceDid, keyKind, hardwareBound }. The device is not
   * usable until an administrator promotes the enrolment with a zone.
   */
  async enroll({ kind = 'software' } = {}) {
    const start = await this._post(`/enrolment/start?kind=device`, undefined, 'device enrolment start failed');
    const pendingDid = start.pending_did;

    let submitBody;
    if (kind === 'hardware') {
      let credential;
      try {
        credential = await startRegistration({
          challenge: start.challenge,
          rp: start.rp,
          user: start.user,
          pubKeyCredParams: start.pubKeyCredParams,
          authenticatorSelection: start.authenticatorSelection,
          timeout: start.timeout,
          attestation: start.attestation,
        });
      } catch (e) {
        throw new DeviceError(`hardware device registration failed: ${e.name}: ${e.message}`);
      }
      submitBody = { pending_did: pendingDid, credential };
      this._kind = 'webauthn';
      this._key = credential.id;
    } else {
      const { key, alg, publicKeyHex } = await DecPKIDevice._generateSoftwareKey();
      submitBody = { pending_did: pendingDid, public_key_hex: publicKeyHex, algorithm: alg };
      this._kind = 'software';
      this._key = key;
      this._alg = alg;
    }

    const result = await this._post('/enrolment/submit', submitBody, 'device enrolment submit failed');
    this._deviceDid = result.did;
    await saveDeviceKey({
      deviceDid: this._deviceDid,
      kind: this._kind,
      alg: this._alg,
      key: this._kind === 'software' ? this._key : null,
      credentialId: this._kind === 'webauthn' ? this._key : null,
    });
    return {
      requestId: result.request_id,
      deviceDid: result.did,
      keyKind: result.key_kind,
      hardwareBound: result.hardware_bound,
    };
  }

  /** Restore a previously enrolled device key from storage. Returns bool. */
  async load() {
    const stored = await loadDeviceKey();
    if (!stored) return false;
    this._deviceDid = stored.deviceDid;
    this._kind = stored.kind;
    this._alg = stored.alg;
    this._key = stored.kind === 'software' ? stored.key : stored.credentialId;
    return true;
  }

  // ── proof of possession ────────────────────────────────────────────────────

  /**
   * Fetch a challenge for the given purpose ('login'|'refresh'|'action') and
   * return a device proof object to send with the request.
   */
  async proveFor(purpose) {
    if (!this._deviceDid) throw new DeviceError('device not enrolled/loaded');
    const { challenge } = await this._post('/device/challenge',
      { purpose, device_did: this._deviceDid }, 'device challenge failed');

    if (this._kind === 'webauthn') {
      const assertion = await startAuthentication({
        challenge: b64url(hexToBytes(challenge)),
        allowCredentials: [{ type: 'public-key', id: this._key }],
        userVerification: 'required',
      });
      return {
        device_did: this._deviceDid,
        challenge,
        kind: 'webauthn',
        payload: {
          authenticatorData: assertion.response.authenticatorData,
          clientDataJSON: assertion.response.clientDataJSON,
          signature: assertion.response.signature,
        },
      };
    }

    // software key: sign the raw challenge bytes
    const algo = this._alg === 'es256' ? { name: 'ECDSA', hash: 'SHA-256' } : { name: 'Ed25519' };
    const sig = await crypto.subtle.sign(algo, this._key, hexToBytes(challenge));
    return {
      device_did: this._deviceDid,
      challenge,
      kind: 'sig',
      payload: { signature: b64url(sig) },
    };
  }

  // ── internal ───────────────────────────────────────────────────────────────

  async _post(path, body, errMsg) {
    const r = await fetch(`${this._base}${path}`, {
      method: 'POST',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!r.ok) {
      const detail = await r.json().catch(() => ({}));
      throw new DeviceError(detail.detail || detail.error || `${errMsg} (${r.status})`);
    }
    return r.json();
  }
}
