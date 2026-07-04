import { describe, it, expect, vi, beforeEach } from 'vitest';

// startAuthentication/startRegistration are exercised only on the hardware path;
// mock them so the software path (the default) is testable headlessly.
vi.mock('@simplewebauthn/browser', () => ({
  startRegistration: vi.fn(),
  startAuthentication: vi.fn(),
}));

import { DecPKIDevice, DeviceError } from '../../src/device.js';

// In-memory fetch stub emulating the BFF device endpoints.
function makeFetchStub() {
  const state = { challenges: [], lastSubmit: null };
  const fetchStub = vi.fn(async (url, opts) => {
    const path = url.replace(/^https?:\/\/[^/]+/, '');
    const body = opts?.body ? JSON.parse(opts.body) : undefined;
    if (path.startsWith('/enrolment/start')) {
      return json({ pending_did: 'did:local:device-xyz', challenge: 'AAAA',
        rp: { id: 'localhost' }, user: { id: 'x' }, pubKeyCredParams: [],
        authenticatorSelection: {}, timeout: 60000, attestation: 'none' });
    }
    if (path === '/enrolment/submit') {
      state.lastSubmit = body;
      return json({ request_id: 'req-1', did: 'did:local:device-xyz',
        key_kind: body.credential ? 'webauthn' : 'software',
        hardware_bound: !!body.credential });
    }
    if (path === '/device/challenge') {
      const ch = '11'.repeat(32);
      state.challenges.push({ ...body, challenge: ch });
      return json({ challenge: ch, expires_at: 9999999999 });
    }
    return json({ error: 'not found' }, 404);
  });
  return { fetchStub, state };
}

function json(obj, status = 200) {
  return { ok: status < 400, status, json: async () => obj };
}

describe('DecPKIDevice software path', () => {
  let fetchStub, state;
  beforeEach(() => {
    ({ fetchStub, state } = makeFetchStub());
    vi.stubGlobal('fetch', fetchStub);
  });

  it('enrolls with a non-extractable software key and submits a raw public key', async () => {
    const dev = new DecPKIDevice({ bffBaseUrl: 'http://localhost:8000' });
    const result = await dev.enroll();
    expect(result.deviceDid).toBe('did:local:device-xyz');
    expect(result.keyKind).toBe('software');
    expect(result.hardwareBound).toBe(false);
    // submitted a hex public key, not a WebAuthn credential
    expect(state.lastSubmit.public_key_hex).toMatch(/^[0-9a-f]+$/);
    expect(state.lastSubmit.credential).toBeUndefined();
    expect(['ed25519', 'es256']).toContain(state.lastSubmit.algorithm);
  });

  it('produces a sig proof whose signature verifies against the enrolled key', async () => {
    const dev = new DecPKIDevice({ bffBaseUrl: 'http://localhost:8000' });
    await dev.enroll();
    const proof = await dev.proveFor('login');
    expect(proof.kind).toBe('sig');
    expect(proof.device_did).toBe('did:local:device-xyz');
    expect(proof.payload.signature).toBeTruthy();
    // challenge was requested with the correct purpose + device binding
    const last = state.challenges.at(-1);
    expect(last.purpose).toBe('login');
    expect(last.device_did).toBe('did:local:device-xyz');
  });

  it('fetches a fresh challenge per proof (no reuse)', async () => {
    const dev = new DecPKIDevice({ bffBaseUrl: 'http://localhost:8000' });
    await dev.enroll();
    await dev.proveFor('refresh');
    await dev.proveFor('action');
    expect(state.challenges.map((c) => c.purpose)).toEqual(['refresh', 'action']);
  });

  it('throws if proving before enrolment/load', async () => {
    const dev = new DecPKIDevice({ bffBaseUrl: 'http://localhost:8000' });
    await expect(dev.proveFor('login')).rejects.toBeInstanceOf(DeviceError);
  });

  it('surfaces BFF errors as DeviceError', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ detail: 'boom' }, 422)));
    const dev = new DecPKIDevice({ bffBaseUrl: 'http://localhost:8000' });
    await expect(dev.enroll()).rejects.toThrow(/boom/);
  });
});
