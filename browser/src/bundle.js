import { decode } from 'cbor-x';
import { encodeCbor } from './cbor-canonical.js';
import { verifyEd25519 } from './crypto.js';
import { BundleValidationError } from './errors.js';

const CURRENT_FORMAT_VERSION = 1;

function toUint8(v) {
  if (v instanceof Uint8Array) return v;
  if (v instanceof ArrayBuffer) return new Uint8Array(v);
  if (Array.isArray(v)) return new Uint8Array(v);
  return v;
}

export function decodeBundle(arrayBuffer) {
  const raw = new Uint8Array(arrayBuffer);
  const m = decode(raw);

  if (m.fmt_ver !== CURRENT_FORMAT_VERSION) {
    throw new BundleValidationError(
      'version',
      `Unknown bundle format version: ${m.fmt_ver} (expected ${CURRENT_FORMAT_VERSION})`
    );
  }

  const identities = (m.identities || []).map((entry) => ({
    record: {
      did: entry.did,
      publicKey: toUint8(entry.pubkey),
      issuedAt: entry.issued_at,
      issuedBy: entry.issued_by,
      validUntil: entry.valid_until ?? null,
      revokedAt: entry.revoked_at ?? null,
      metadata: entry.meta || {},
    },
    proof: {
      leafHash: toUint8(entry.proof.leaf),
      siblings: (entry.proof.siblings || []).map((s) => ({
        h: toUint8(s.h),
        s: s.s,
      })),
      root: toUint8(entry.proof.root),
    },
  }));

  const signatures = (m.signatures || []).map((sig) => ({
    validatorDid: sig.val_did,
    validatorPubkey: toUint8(sig.val_pk),
    signature: toUint8(sig.sig),
  }));

  return {
    fmtVer: m.fmt_ver,
    snapBlock: m.snap_block,
    snapRoot: toUint8(m.snap_root),
    issuedAt: m.issued_at,
    expiresAt: m.expires_at,
    threshold: m.threshold,
    valSet: m.val_set || [],
    identities,
    signatures,
  };
}

// Re-encode the canonical signing payload (same structure as Python's serialise_bundle_for_signing)
// Must match: cbor2.dumps(m, canonical=True) with signatures=[]
function buildSigningPayload(bundle) {
  const identitiesCbor = bundle.identities.map((entry) => ({
    did: entry.record.did,
    issued_at: entry.record.issuedAt,
    issued_by: entry.record.issuedBy,
    meta: entry.record.metadata,
    proof: {
      leaf: entry.proof.leafHash,
      root: entry.proof.root,
      siblings: entry.proof.siblings.map((s) => ({ h: s.h, s: s.s })),
    },
    pubkey: entry.record.publicKey,
    revoked_at: entry.record.revokedAt,
    valid_until: entry.record.validUntil,
  }));

  // Keys must be sorted canonically (CBOR canonical = lexicographic key order)
  const payload = {
    expires_at: bundle.expiresAt,
    fmt_ver: bundle.fmtVer,
    identities: identitiesCbor,
    issued_at: bundle.issuedAt,
    signatures: [],
    snap_block: bundle.snapBlock,
    snap_root: bundle.snapRoot,
    threshold: bundle.threshold,
    val_set: bundle.valSet,
  };

  return encodeCbor(payload);
}

function toHex(u8) {
  return Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
}

/** Default client-side quorum floor: at least one valid trusted signature. */
export const DEFAULT_MIN_QUORUM = 1;

/**
 * Signatures a bundle needs. A non-numeric threshold counts as unsatisfiable
 * rather than as zero, so a malformed bundle fails closed.
 */
export function requiredQuorum(bundleThreshold, minQuorum = DEFAULT_MIN_QUORUM) {
  const t = Number.isInteger(bundleThreshold) ? bundleThreshold : Infinity;
  const m = Number.isInteger(minQuorum) && minQuorum >= 0 ? minQuorum : DEFAULT_MIN_QUORUM;
  return Math.max(t, m);
}

/**
 * @param {object} bundle decoded bundle
 * @param {string[]|Uint8Array[]|null} trustedValidatorKeys optional pinned validator
 *   public keys (hex strings or raw bytes). When given, only signatures from these
 *   keys count toward the quorum threshold; without it, the keys embedded in the
 *   bundle are trusted. Duplicate signatures from the same validator count once.
 * @param {number} minQuorum client-side floor on the number of valid signatures.
 *   The bundle's own threshold is attacker-controlled: a forged bundle can declare
 *   threshold 0 and carry no signatures. The quorum required is
 *   max(bundle.threshold, minQuorum).
 */
export async function validateBundle(bundle, trustedValidatorKeys = null, minQuorum = DEFAULT_MIN_QUORUM) {
  if (bundle.fmtVer !== CURRENT_FORMAT_VERSION) {
    throw new BundleValidationError('version', `Unsupported format version: ${bundle.fmtVer}`);
  }

  const now = Math.floor(Date.now() / 1000);
  if (bundle.expiresAt <= now) {
    throw new BundleValidationError('expired', 'Bundle has expired');
  }

  const trusted = trustedValidatorKeys
    ? new Set(trustedValidatorKeys.map((k) => (typeof k === 'string' ? k.toLowerCase() : toHex(k))))
    : null;

  const signingPayload = buildSigningPayload(bundle);

  const validSigners = new Set();
  for (const sig of bundle.signatures) {
    const pkHex = toHex(sig.validatorPubkey);
    if (trusted && !trusted.has(pkHex)) continue; // unpinned keys don't count
    const ok = await verifyEd25519(sig.validatorPubkey, signingPayload, sig.signature);
    if (ok) validSigners.add(pkHex);
  }

  const needed = requiredQuorum(bundle.threshold, minQuorum);
  if (validSigners.size < needed) {
    throw new BundleValidationError(
      'quorum',
      `Quorum failure: ${validSigners.size} valid signatures from distinct trusted validators, need ${needed}`
    );
  }

  // Attach valid signature count for downstream use
  bundle._validSigCount = validSigners.size;
  return bundle;
}
