# Research: Device Identity & Device-Bound Sessions

**Feature**: 011-device-identity | **Date**: 2026-07-04

All Technical Context entries were resolvable from the existing codebase and the two
spec clarifications; no external research agents were needed. Decisions below record
what was chosen and what was rejected.

## R1. Device representation in the bundle

**Decision**: Devices are ordinary `IdentityRecord`s whose `metadata` map carries
`{"type": "device", "zone": "<name>", "hardware_bound": true|false}`. No bundle format
change, no core-library change.

**Rationale**: `serialise_record` already includes `meta` in the signed, Merkle-proven
record bytes, and both the Python `BundleCache` and the browser `decodeBundle` already
surface it. Validator co-signing of the bundle therefore already attests the device
facts — exactly the property the spec demands (validator-attested, never self-asserted).

**Alternatives considered**: (a) a new record type / format version — rejected: format
churn for zero gain, breaks Principle IV's minimalism; (b) a separate device registry
file at the BFF (device-id-poc's `device-certs.json` model) — rejected: single point of
trust, violates Principle I, and was the explicit anti-goal of porting this feature.

## R2. Device key mechanism per mode (from spec clarification 1)

**Decision**:
- **Required mode**: WebCrypto non-extractable signing key generated on-device
  (`extractable: false`), the `CryptoKey` handle persisted in IndexedDB (structured
  clone keeps it non-extractable). Ed25519 where the browser supports it in WebCrypto;
  ECDSA P-256 (ES256) fallback otherwise. Proofs are silent (no user gesture).
- **Hardware-bound-required mode**: the device key is a WebAuthn **platform
  authenticator** credential created specifically for the device (distinct from any
  user passkey), with `authenticatorAttachment: "platform"` and **BE flag = 0**
  required at enrolment (the flags parsing added in the session-hardening work).
  Each proof is a WebAuthn assertion → user-verification gesture per proof.

**Rationale**: matches the clarified UX split; BE=0 is the only browser-observable
signal that a credential is device-resident rather than synced; the existing
`verify_assertion` (with origin/rpIdHash/UP/UV checks) verifies the hardware proof path
with no new crypto code.

**Alternatives considered**: platform authenticator for all modes — rejected (gesture
per silent refresh is unacceptable friction, per clarification); software key for all
modes — rejected (makes `hardware_bound` unattestable in-browser); native agent /
OS-level key store — deferred to future work alongside DBSC(E).

## R3. Proof format

**Decision**: a device proof is `{device_did, kind, payload}`:
- `kind: "sig"` (software key): `payload = {signature_b64}` — a signature over the raw
  challenge bytes. Verified against the device record's public key from the bundle
  (ed25519 or es256, mirroring `verify_assertion`'s dual-algorithm handling).
- `kind: "webauthn"` (hardware key): `payload = {authenticatorData, clientDataJSON,
  signature}` — a standard assertion whose clientData challenge is the device
  challenge. Verified by the existing `verify_assertion` with the device's public key,
  `expected_origins`, `expected_rp_id`, and `require_uv=True`.

Replay safety comes from the challenge, not the proof: challenges are single-use and
time-limited (R4), and each challenge records the purpose (`login` / `refresh` /
`action`) and, once bound, the device DID — so a proof cannot be redirected to a
different operation.

**Rationale**: two thin verification paths that both reduce to "signature over a
server-issued nonce by the bundle-registered key"; no JWT/DPoP token format is needed
at prototype scale, keeping the credential surface minimal.

**Alternatives considered**: RFC 9449 DPoP JWTs — rejected for the prototype (adds a
token format and header canonicalization for no added security over single-use
challenges); HTTP request signing (signing method+path+body) — deferred: challenge
purpose-binding covers the demo threat model; noted as a production upgrade in the
contract doc.

## R4. Challenge store and lifetime

**Decision**: new `device_challenges` table in `SqliteSessionStore` (challenge_hex PK,
purpose, session/refresh binding where applicable, issued_at, expires_at), 60-second
TTL, consumed atomically on use, pruned on startup — the exact semantics of the
existing login challenge table. This resolves the one Outstanding item from
clarification (challenge lifetime = 60s, matching login challenges).

**Alternatives considered**: reusing the existing `challenges` table with a type
column — rejected: that table's row shape is login-specific (credential_id,
public_key_hex); overloading it invites confusion for no schema savings.

## R5. Session ↔ device binding

**Decision**: `refresh_tokens` gains a `device_did` column; the session JWT gains a
`dev` claim carrying the device DID. Refresh verifies the fresh proof's device DID ==
the stored `device_did`; privilege-gated actions verify proof DID == the JWT's `dev`
claim. Mode `off` leaves both empty and all checks skipped.

**Rationale**: the JWT claim lets the privileged-action path verify without a DB read
(claim is already signature-protected); the column makes refresh binding survive
restarts via the existing SQLite persistence.

## R6. Zone → privilege resolution

**Decision**: device zone comes from the bundle record's `meta.zone` (fresh from
`BundleCache` per request, which now enforces expiry fail-closed); the zone→privilege
map is deployment config in `bff/zones.json`, read fresh on every request
(device-id-poc's instant-effect pattern). New endpoint `POST /api/privileged-action`
declares `required_privilege`.

**Alternatives considered**: privileges in the bundle itself — rejected for the
prototype: privilege catalogs are deployment policy, not identity facts; putting them
in the bundle would force a quorum action for every privilege tweak (the spec
assumption already records this split).

## R7. Device enrolment flow

**Decision**: reuse the enrolment pipeline end-to-end. `/enrolment/start|submit` gain a
device variant (`request_type: "device"`): the browser generates the device key (R2),
submits the public key (software path) or a WebAuthn registration (hardware path —
where BE=0 is enforced and `hardware_bound` is derived, per the flags-byte work).
Promotion reuses the quorum scripts; a new `scripts/enrol-device.sh` wraps
`enrol-sign` + `promote` + `decpki register --meta type=device zone=<z>
hardware_bound=<b>` + bundle regeneration, with the **zone supplied by the promoting
administrator** (validator-attested, not device-requested).

**Rationale**: US1 falls out of existing machinery; the only genuinely new decision —
who fixes the metadata — lands with the validators at promotion time, exactly as the
spec requires.

## R8. Mode configuration

**Decision**: `DEVICE_BINDING_MODE` env var: `off` (default) | `required` |
`hardware`. Read per request (like `REQUIRE_DEVICE_BOUND`) so tests and demos can flip
modes without restarts; documented alongside the existing env vars in `bff/main.py`.

## R9. DBSC(E) slot (FR-016 documentation requirement)

**Decision**: the contract doc records that the `Required`-mode software key + challenge
flow occupies the same architectural slot DBSC standardizes: when DBSC(E) matures, the
browser-held WebCrypto key is replaced by the browser-native session key and
`/device/challenge` + refresh-proof collapse into the DBSC refresh endpoint, with the
bundle-enrolled device DID mapped via DBSC(E) attestation. No code is written against
DBSC now.

## R10. Back-compat guarantee (SC-004)

**Decision**: all new request fields are optional in mode `off`; new tables/columns are
additive with defaults; `/login/*` responses are unchanged in mode `off`. The full
existing pytest + vitest suites are the regression gate and must pass with no test
edits other than new files.
