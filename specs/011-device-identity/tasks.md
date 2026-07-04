# Tasks: Device Identity & Device-Bound Sessions

**Input**: Design documents from `/specs/011-device-identity/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/bff-device-endpoints.md, quickstart.md

**Tests**: INCLUDED — SC-007 mandates every distinct rejection reason be covered by at least one automated test, and SC-004 makes the existing suites a regression gate.

**Organization**: Tasks are grouped by user story so each story is an independently testable increment.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: US1 (enrolment), US2 (device-bound sessions), US3 (modes & privileges), US4 (revocation)

## Phase 1: Setup

**Purpose**: Config surface and module skeletons every story builds on

- [x] T001 Create demo zone→privilege catalog in bff/zones.json (HighSecurityZone / LowSecurityZone per data-model.md)
- [x] T002 Add DEVICE_BINDING_MODE (off|required|hardware, default off, read per request) and zones.json to the env-var docstring in bff/main.py
- [x] T003 [P] Create browser/src/device.js module skeleton and extend browser/src/index.d.ts with DeviceIdentity/DeviceProof/BindingMode types

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Challenge store and proof verification — required by US2, US3, US4

- [x] T004 Add device_challenges table (challenge_hex PK, purpose, device_did, issued_at, expires_at) with issue/consume/prune methods to SqliteSessionStore in bff/session.py (60s TTL, single-use atomic consume, startup prune per data-model.md)
- [x] T005 Create bff/device.py: device record lookup via BundleCache (meta.type=="device", zone, hardware_bound; inactive/expired ⇒ None, fail closed) and verify_device_proof() covering kind="sig" (ed25519/es256 over raw challenge bytes) and kind="webauthn" (delegate to verify_assertion with require_uv=True), returning distinct FR-014 rejection reasons
- [x] T006 [P] Unit tests for device_challenges (single-use, expiry, purpose/DID mismatch, restart persistence) in bff/tests/test_device_binding.py
- [x] T007 [P] Unit tests for verify_device_proof (valid sig, valid webauthn, wrong key, wrong kind, unknown device, expired bundle fail-closed) in bff/tests/test_device_binding.py

**Checkpoint**: foundation ready — user story phases can start

---

## Phase 3: User Story 1 — Enroll a device as a first-class identity (P1) 🎯 MVP

**Goal**: Devices become quorum-signed DIDs in the bundle with validator-attested zone and hardware_bound facts.

**Independent Test** (quickstart US1): enroll → promote with 2 validators → `decpki verify` the device DID offline with pinned keys; sub-quorum enrolment never reaches the bundle.

- [x] T008 [US1] Extend POST /enrolment/start with kind=device variant (returns request_kind, WebAuthn platform-attachment options for the hardware path) in bff/main.py
- [x] T009 [US1] Extend POST /enrolment/submit device variant in bff/main.py: software path (public_key_hex + algorithm) and hardware path (WebAuthn credential, reject BE=1 with "synced credential not accepted for device enrolment"); record key_kind and derived hardware_bound eligibility in enrolment metadata per data-model.md
- [x] T010 [P] [US1] Create scripts/enrol-device.sh: quorum-sign + promote + `decpki register --meta type=device zone=<admin-supplied> hardware_bound=<derived>` + bundle regeneration (mirror scripts/promote-enrolment.sh)
- [x] T011 [US1] Implement software device key lifecycle in browser/src/device.js: generate non-extractable WebCrypto key (Ed25519, ES256 fallback), persist CryptoKey handle via browser/src/storage.js, enrolDevice() calling the enrolment endpoints
- [x] T012 [US1] Implement hardware device credential path in browser/src/device.js: platform-authenticator registration for the device credential, distinct from user passkey
- [x] T013 [P] [US1] BFF enrolment tests in bff/tests/test_device_enrolment.py: software enrolment ⇒ hardware_bound=false; hardware enrolment BE=0 accepted / BE=1 rejected; promoted device DID carries meta into bundle (generate real bundle, assert meta round-trips)
- [x] T014 [P] [US1] Browser tests for device key lifecycle and enrolment flow in browser/tests/unit/device.test.js
- [x] T015 [US1] Add device enrolment UI to the demo (new browser/demo/device.html or section in browser/demo/register.html) showing device DID, key kind, and enrolment status

**Checkpoint**: US1 delivers a verifiable, quorum-governed device inventory on its own

---

## Phase 4: User Story 2 — Device-bound login and refresh (P2)

**Goal**: Sessions record their device; refresh requires fresh proof from that same device.

**Independent Test** (quickstart US2): copied tokens fail refresh from a keyless profile (`device proof required`) and from a differently-enrolled profile (`device does not match session`); originating device keeps refreshing; replayed proof rejected.

- [x] T016 [US2] Add POST /device/challenge endpoint (purpose login|refresh|action, optional device_did binding) in bff/main.py per contracts/bff-device-endpoints.md
- [x] T017 [US2] Extend POST /login/complete in bff/main.py: mode-aware device_proof verification with distinct FR-014 errors; add dev claim to session JWT and device_did to refresh token row (extend issue_session_token/issue_refresh_token in bff/session.py)
- [x] T018 [US2] Extend POST /login/refresh in bff/main.py: fresh refresh-purpose proof, proof DID must equal stored device_did ("device does not match session"), legacy empty-device sessions fail closed under binding modes (FR-015)
- [x] T019 [US2] Extend browser/src/session.js: when device binding configured, fetch challenge and attach device proof (via device.js signChallenge) on login and every refresh
- [x] T020 [US2] Add device_did to session listings in SqliteSessionStore.list_sessions (bff/session.py) and the /api/sessions response (bff/main.py); surface it in browser/demo/sessions.html
- [x] T021 [P] [US2] BFF binding tests in bff/tests/test_device_binding.py: full FR-014 matrix at login and refresh (no proof, unknown device, mismatched device, replayed challenge, expired challenge), plus mode=off ignores proofs entirely
- [x] T022 [P] [US2] Browser tests for login/refresh proof attachment and failure surfacing in browser/tests/unit/device.test.js

**Checkpoint**: stolen tokens are dead off-device; US1+US2 is the security MVP

---

## Phase 5: User Story 3 — Enforcement modes and zone-based privileges (P3)

**Goal**: off/required/hardware modes; privilege-gated actions resolve device→zone→privileges fresh per request and demand a per-request device proof.

**Independent Test** (quickstart US3): same request across the three modes (software-key device passes off/required, fails hardware); privilege not granted to zone denied regardless of mode; valid token without matching action proof denied.

- [x] T023 [US3] Implement zone→privilege resolution in bff/device.py: zone from bundle meta (fresh per request), privileges from bff/zones.json read fresh per request, unknown zone ⇒ no privileges
- [x] T024 [US3] Add POST /api/privileged-action in bff/main.py with ordered checks (session → known privilege → action-purpose device proof matching JWT dev claim → zone grants privilege) and one observable log line per decision (FR-014/SC-007)
- [x] T025 [US3] Enforce hardware mode across login/refresh/action in bff/device.py + bff/main.py: require meta.hardware_bound==true AND proof kind=="webauthn" ("device not hardware-bound")
- [x] T026 [US3] Extend GET /api/me in bff/main.py with display-only device block (device_did, zone, hardware_bound resolved fresh from bundle)
- [x] T027 [US3] Add privileged-action demo UI with mode indicator and per-reason error display to browser/demo (extend index.html or sessions.html; wire device.js action proofs)
- [x] T028 [P] [US3] Privilege/mode tests in bff/tests/test_privileged_action.py: 3-mode matrix, privilege denied, cross-device action with valid token denied, zone reassignment reflected after bundle refresh (SC-006)

**Checkpoint**: full policy story demonstrable end-to-end

---

## Phase 6: User Story 4 — Device revocation, fail closed (P4)

**Goal**: quorum revocation kills device logins/refreshes within one bundle window; expired bundle refuses all device-bound operations.

**Independent Test** (quickstart US4): revoke + regen bundle ⇒ next refresh rejected; expired bundle ⇒ everything device-bound refused until fresh bundle.

- [x] T029 [US4] Verify and (only if gaps exist) close the revocation path in bff/device.py: revoked/absent device ⇒ "unknown or inactive device" on login, refresh, and action; expired bundle ⇒ same, fail closed (BundleCache already enforces expiry — this task proves it end-to-end for devices)
- [x] T030 [P] [US4] Revocation tests in bff/tests/test_device_binding.py: revoked device rejected at refresh and fresh login; expired bundle rejects all device-bound ops; un-revoked devices unaffected
- [ ] T031 [US4] Walk quickstart US4 against the live demo (revoke via decpki revoke + bundle regen) and record the verified commands in specs/011-device-identity/quickstart.md

**Checkpoint**: all four stories complete

---

## Phase 7: Polish & Cross-Cutting

- [x] T032 [P] Add a Device identity section to README.md: enrolment flow, the three modes, gesture-friction note, and the DBSC(E) slot (FR-016/R9, mirroring contracts doc)
- [x] T033 [P] Finalize browser/src/index.d.ts device types and JSDoc on browser/src/device.js public API
- [x] T034 Run full regression gate: `python3 -m pytest bff/tests tests` and `pnpm -C browser test` with DEVICE_BINDING_MODE unset — zero modifications to pre-existing test files (SC-004)
- [ ] T035 Time the quickstart US1→US3 happy path end-to-end with demo tooling; must complete in under five minutes (SC-005); fix tooling friction if it doesn't

---

## Dependencies

```text
Phase 1 (Setup) ──→ Phase 2 (Foundational) ──→ US2 (Phase 4) ──→ US3 (Phase 5) ──→ Phase 7
                                    │
Phase 1 ──→ US1 (Phase 3) ──────────┴──→ (US2 needs enrolled devices from US1 to test end-to-end;
                                          unit tests in US2 can stub bundle records)
US4 (Phase 6) depends on US2 (needs device-bound sessions to revoke); runs before/with Phase 7
```

- US1 depends only on Phase 1 (enrolment path doesn't need challenges) — it can start immediately after setup and in parallel with Phase 2.
- US2 depends on Phase 2 + enrolled device fixtures (real via US1 or synthetic bundle records in tests).
- US3 depends on US2 (sessions carry dev claim) + T001 (zones.json).
- US4 depends on US2; T029/T030 are mostly verification given BundleCache's existing fail-closed behaviour.

## Parallel Execution Examples

- **After Phase 1**: T004+T005 (Phase 2, one dev) in parallel with T008–T015 (US1, another dev) — different files except bff/main.py; coordinate T008/T009 vs T016+ ordering.
- **Within US1**: T010 (script), T013 (bff tests), T014 (browser tests) are [P] once T008/T009/T011 exist.
- **Within US2**: T021 and T022 are [P] after T016–T019.
- **Phase 7**: T032 and T033 are [P]; T034/T035 are sequential gates at the end.

## Implementation Strategy

**MVP = Phase 1 + Phase 3 (US1)**: a quorum-governed, offline-verifiable device inventory — valuable alone, zero session-path risk (mode stays off).

**Security increment = + Phase 2 + Phase 4 (US2)**: device-bound sessions; SC-001 demonstrable. This is the headline demo.

**Full feature = + US3 + US4 + Polish**: policy modes, privileged actions, revocation, docs. At every increment mode `off` keeps the existing product byte-compatible (SC-004 gate runs in T034, but keep the suites green continuously).
