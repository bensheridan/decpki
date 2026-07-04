# Implementation Plan: Device Identity & Device-Bound Sessions

**Branch**: `main` (spec dir: `011-device-identity`) | **Date**: 2026-07-04 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/011-device-identity/spec.md`

## Summary

Enroll devices as first-class DIDs in the trust bundle (same quorum flow as user
identities, with validator-attested `zone` and `hardware_bound` metadata), then bind
sessions to enrolled devices: login, refresh, and privilege-gated actions require proof
of possession of the enrolled device key. Three deployment modes (off / required /
hardware-bound-required). No mTLS, no new credential class: devices are DID + keypair
records whose metadata already fits the existing bundle format — the core `decpki`
library needs no changes. The work is concentrated in the BFF (device challenges, proof
verification, session binding, zone→privilege resolution) and the browser SDK (device
key lifecycle, proof signing), plus demo tooling.

## Technical Context

**Language/Version**: Python 3.11+ (BFF, decpki core, CLI); JavaScript ES2022 (browser SDK); Node 24 + pnpm for browser tooling (per 010)

**Primary Dependencies**: FastAPI, `cryptography`, `cbor2`, `python-jose` (existing — no additions); browser: WebCrypto, `@simplewebauthn/browser`, `idb`, `cbor-x` (existing — no additions)

**Storage**: SQLite via `SqliteSessionStore` (extended: device challenges table, `device_did` on refresh tokens); file-based enrolment store (reused); trust bundle CBOR (unchanged format — device facts ride in the existing per-record `meta` map); `bff/zones.json` deployment config (new)

**Testing**: pytest (`bff/tests/`, `tests/`), vitest (`browser/tests/`)

**Target Platform**: localhost demo — BFF on FastAPI/uvicorn, browser demo pages, CLI; browser-first and cross-platform (no OS cert stores, no mTLS)

**Project Type**: web service (BFF) + browser library + CLI — existing three-part layout

**Performance Goals**: demo scale; challenge issuance and proof verification are single-signature operations (sub-millisecond server-side); no measurable regression to existing login/refresh latency in mode `off`

**Constraints**: offline-first verification (device facts resolved from the cached bundle, zero network calls); fail closed on bundle expiry; mode `off` must be byte-for-byte behaviour-compatible (entire existing suite passes unchanged); device private keys never extractable by application code

**Scale/Scope**: single-digit devices/zones in demo; design supports the same cardinality as user identities (bundle-bounded)

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Assessment | Status |
|---|---|---|
| I. Decentralized Trust | Device DIDs require the same 2-of-3 validator co-signing and appear only in quorum-signed bundles; no side registry (`device-certs.json`-style files are explicitly rejected — bundle is the sole source of device truth) | PASS |
| II. Offline-First Verification | Device identity, zone, and hardware-bound status resolve from the cached bundle with zero network calls; expired bundle fails closed (FR-010) | PASS |
| III. Cryptographic Auditability | Device enrolment and revocation are identity-log records like any other; Merkle-provable inclusion | PASS |
| IV. Minimal Credential Surface | Devices are DID + keypair — no new credential class. Ed25519 preferred; ES256 (P-256) accepted as fallback where the platform key store cannot do Ed25519 (WebCrypto/platform authenticators). This extends the ES256 deviation already accepted for WebAuthn user credentials in features 004/005 | PASS (precedented deviation — see Complexity Tracking) |
| V. Explicit Revocation Policy | Option B (short-lived bundles) reused verbatim for devices; revocation lag = bundle expiry, documented in spec US4/FR-013 | PASS |
| VI. Validator Quorum Governance | Device promotion and revocation go through the existing quorum tooling (`enrol-sign`, `promote`, `revoke`) | PASS |

**Post-Phase-1 re-check**: design artifacts introduce no new trust anchors, no
self-signed shortcuts, no network calls on the verification path. Gate holds.

## Project Structure

### Documentation (this feature)

```text
specs/011-device-identity/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/
│   └── bff-device-endpoints.md
└── tasks.md             # Phase 2 output (/speckit-tasks — NOT created by /speckit-plan)
```

### Source Code (repository root)

```text
src/decpki/              # NO CHANGES — meta map already carries device facts
cli/                     # NO CHANGES — `decpki register --meta` already sufficient

bff/
├── main.py              # extended: device enrolment fields, /device/challenge,
│                        #   device proof on /login/complete, /login/refresh,
│                        #   new POST /api/privileged-action
├── session.py           # extended: device_challenges table, device_did on
│                        #   refresh_tokens, `dev` claim in session JWT
├── device.py            # NEW: proof verification (software sig + WebAuthn assertion
│                        #   paths), mode policy, zone→privilege resolution
├── zones.json           # NEW: deployment zone→privilege map (demo catalog)
└── tests/
    ├── test_device_enrolment.py   # NEW
    ├── test_device_binding.py     # NEW
    └── test_privileged_action.py  # NEW

browser/
├── src/
│   ├── device.js        # NEW: device key lifecycle (WebCrypto non-extractable /
│   │                    #   platform authenticator), challenge fetch, proof signing
│   ├── session.js       # extended: device proof on login/refresh when configured
│   └── index.d.ts       # extended types
├── demo/                # extended: device enrolment + privileged action demo page
└── tests/unit/device.test.js      # NEW

scripts/
└── enrol-device.sh      # NEW: promote a device enrolment (wraps existing quorum flow
                         #   with --meta type=device zone=... hardware_bound=...)
```

**Structure Decision**: existing three-part layout (Python core+BFF, browser SDK, CLI)
is retained; the feature deliberately adds zero core-library surface. All new logic
lives at the BFF/SDK edges, mirroring how features 004–008 were layered.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| ES256 (P-256) fallback alongside ed25519 for device keys (Principle IV names ed25519 only) | Hardware-backed keys in browsers (WebCrypto in some engines, platform authenticators, TPM/Secure Enclave) are P-256-first; Ed25519 WebCrypto support is still uneven and the Secure Enclave is P-256-only | "Ed25519-only" would exclude exactly the hardware-bound devices the feature exists to support; precedent: features 004/005 already accepted ES256 for WebAuthn user credentials for the same reason |
