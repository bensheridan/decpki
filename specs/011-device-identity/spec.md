# Feature Specification: Device Identity & Device-Bound Sessions

**Feature Branch**: `011-device-identity`

**Created**: 2026-07-04

**Status**: Draft

**Input**: User description: "Device identity: enroll workstations/devices as first-class identities in the trust bundle, and bind user sessions to enrolled devices. Devices get their own DID with a device public key, enrolled through the same multi-validator quorum flow as user identities; the enrollment records whether the key is hardware-bound (an attestation fact recorded by validators at enrollment, not self-asserted) and policy metadata such as a zone. The BFF resolves device → zone → privileges from bundle metadata on every request. Sessions become device-bound: at login the client proves possession of the enrolled device key in addition to the user's WebAuthn assertion, and every session refresh must re-prove possession; the BFF cross-checks that the device presented matches the device recorded in the session. Device revocation follows the existing quorum model, fail closed within bundle expiry. Policy modes: off / required / hardware-bound-required. Browser-first, no mTLS dependency. Lessons ported from device-id-poc: credential-vs-claim cross-checking, instant-effect policy resolution, hardware-origin gating as an explicit mode."

## Clarifications

### Session 2026-07-04

- Q: What holds the device key, and what does a refresh feel like to the user in each mode? → A: Split by mode — a silent non-extractable software key satisfies `Required`; a hardware-resident platform-authenticator credential is what `Hardware-bound-required` demands (user gesture per proof).
- Q: Is the device proof enforced at refresh only, or also on protected actions? → A: Refresh plus a fresh per-request device proof on privilege-gated actions; ordinary authenticated endpoints are unchanged. A stolen access token therefore cannot invoke privileged actions from another device even within its lifetime.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Enroll a device as a first-class identity (Priority: P1)

An administrator enrolls a workstation (or other device) into the trust fabric. The device
generates a keypair whose private key never leaves the device, and submits an enrolment
request carrying its public key. Validators review the request, record whether the key is
hardware-bound (a fact attested at enrolment — never self-asserted by the device later),
attach policy metadata (at minimum a zone), and co-sign it at the existing quorum
threshold. Once promoted, the device appears in the trust bundle as its own DID, and any
bundle holder can verify the device's identity, zone, and hardware-binding status
completely offline.

**Why this priority**: Everything else in this feature depends on devices existing as
verifiable identities. On its own it already delivers value: an offline-verifiable,
quorum-governed device inventory that replaces ad-hoc device registries.

**Independent Test**: Enroll a device via the enrolment flow, promote it with two
validator signatures, regenerate the bundle, and verify the device DID (including its
zone and hardware-bound flag) against the bundle with zero network calls.

**Acceptance Scenarios**:

1. **Given** a device with a newly generated keypair, **When** it submits an enrolment
   request and two of three validators co-sign it, **Then** the device DID appears in the
   next trust bundle with its public key, zone, and hardware-bound status.
2. **Given** a device enrolment with fewer co-signatures than the quorum threshold,
   **When** bundle generation runs, **Then** the device DID does not appear in the bundle
   and cannot be used for device-bound sessions.
3. **Given** a bundle containing a device DID, **When** any bundle holder verifies that
   DID offline, **Then** verification succeeds using only local computation and reports
   the device's zone and hardware-bound status.
4. **Given** an enrolment request, **When** the device attempts to declare itself
   hardware-bound without validator attestation, **Then** the hardware-bound status
   recorded in the bundle is the validators' determination, not the device's claim.

---

### User Story 2 - Device-bound login and refresh (Priority: P2)

A user logs in from an enrolled device. In addition to the existing passkey ceremony, the
client proves possession of the enrolled device's private key by signing a fresh
server-issued challenge. The resulting session records which device it was created on.
Every subsequent session refresh requires a fresh proof of possession from the same
device, and the service cross-checks the device presented against the device recorded in
the session — a session minted on device A can never be refreshed or extended from
device B, even by someone holding all of device A's session tokens.

**Why this priority**: This closes the project's known bearer-token gap — stolen session
or refresh tokens become unusable off the enrolled device — and is the core security
property the feature exists to deliver.

**Independent Test**: Log in with a device proof, copy the session and refresh tokens to
a second client that has a different (or no) enrolled device key, and confirm every
refresh attempt from the second client is rejected while the original device continues to
refresh successfully.

**Acceptance Scenarios**:

1. **Given** an enrolled, active device and an enrolled user, **When** the user logs in
   and the client returns both a valid passkey assertion and a valid device-key proof
   over the server's challenge, **Then** a session is issued and records that device's
   DID.
2. **Given** a session bound to device A, **When** a refresh is attempted with a proof
   signed by device B's key (or with no device proof), **Then** the refresh is rejected
   and the session is not extended.
3. **Given** a session bound to device A, **When** a refresh is attempted from device A
   with a fresh, valid proof, **Then** the refresh succeeds as today.
4. **Given** a device proof whose challenge has already been used once, **When** it is
   replayed, **Then** the request is rejected.
5. **Given** a login attempt from a device whose DID is not present or not active in the
   current bundle, **When** device binding is required, **Then** login is refused with a
   clear reason.

---

### User Story 3 - Enforcement modes and zone-based privileges (Priority: P3)

An operator of the service selects one of three device-binding modes. **Off** preserves
today's behaviour exactly. **Required** demands a valid proof from any enrolled, active
device. **Hardware-bound-required** additionally demands the device's enrolment records a
hardware-bound key. Independently, protected actions can require a named privilege; the
service resolves the session's device → zone → privileges from bundle metadata on every
request, so what a session may do always reflects the current bundle rather than anything
cached at login.

**Why this priority**: Modes make the feature adoptable incrementally (demo and existing
deployments keep working with binding off), and zone-based privileges turn device
identity into something useful for authorization, not just session hardening.

**Independent Test**: Run the same protected-action request under each of the three modes
with a software-backed enrolled device: succeeds under Off and Required, is rejected
under Hardware-bound-required; then confirm a privilege not granted to the device's zone
is rejected regardless of mode.

**Acceptance Scenarios**:

1. **Given** binding mode Off, **When** existing clients log in and refresh without any
   device proof, **Then** behaviour is unchanged from the previous release.
2. **Given** binding mode Required and a device whose enrolment records
   hardware-bound = false, **When** the user logs in with a valid device proof, **Then**
   login succeeds.
3. **Given** binding mode Hardware-bound-required and the same device, **When** login is
   attempted, **Then** it is rejected with a reason indicating the hardware-binding
   requirement.
4. **Given** a session bound to a device in a zone granting privilege X but not Y,
   **When** the session requests a protected action requiring Y, **Then** the action is
   denied while actions requiring X succeed.
5. **Given** a valid session token copied to another device, **When** it is used to
   request a privilege-gated action without a proof from the session's device, **Then**
   the action is denied even though the token itself is valid and unexpired.
6. **Given** a device's zone assignment changes in a newly published bundle, **When** the
   service next refreshes its bundle, **Then** the very next protected-action request
   reflects the new zone's privileges without the user re-authenticating.

---

### User Story 4 - Device revocation, fail closed (Priority: P4)

When a device is lost, compromised, or decommissioned, validators revoke its DID through
the existing quorum revocation flow. Once a bundle without the active device is in effect
— and at the latest when the previous bundle expires — the device can no longer complete
logins or refreshes, and sessions bound to it stop being extendable. An expired bundle
means no device-bound operation succeeds at all (fail closed), preserving the project's
"bundle expiry bounds revocation lag" guarantee for devices exactly as it holds for users.

**Why this priority**: Revocation mostly reuses existing machinery; it is essential for
completeness but delivers after the enrolment and binding stories exist.

**Independent Test**: Revoke an enrolled device via quorum, republish the bundle, and
confirm the next refresh from that device is rejected; separately, let the bundle expire
and confirm all device-bound operations are refused until a fresh bundle arrives.

**Acceptance Scenarios**:

1. **Given** an active session bound to device A, **When** device A is revoked by quorum
   and the service picks up the new bundle, **Then** the next refresh from device A is
   rejected.
2. **Given** the service's current bundle has expired and no fresh bundle is available,
   **When** any device-bound login or refresh is attempted, **Then** it is rejected
   (fail closed).
3. **Given** a revoked device, **When** it attempts a fresh login, **Then** login is
   refused because the device DID is not active in the bundle.

---

### Edge Cases

- A device is wiped or its key is otherwise lost: the device cannot prove possession and
  must be re-enrolled as a new device DID; sessions bound to the old DID expire naturally
  and the old DID should be revoked.
- Binding mode is switched from Off to Required while sessions created without device
  binding are still live: those sessions cannot present a device proof and MUST fail
  closed at their next refresh, forcing re-login.
- A device is enrolled and promoted but the service still holds an older bundle that does
  not include it: device-bound login fails until the service's bundle refreshes; the
  error must distinguish "unknown device" from "invalid proof".
- The same physical machine is enrolled twice (old and new DID): both are independently
  valid identities; policy hygiene (revoking the stale one) is an operational concern the
  demo documentation must call out.
- A challenge is issued but never used, or used after its validity window: expired
  challenges are rejected and pruned; a proof is single-use.
- A user enrolled in the bundle logs in from an enrolled device in a zone with no
  privileges: login succeeds, but every privilege-gated action is denied.
- Clock skew between client and service: challenge lifetimes must tolerate ordinary skew
  without weakening single-use semantics.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST allow a device to be enrolled as its own DID carrying a
  device public key, using the same enrolment request → validator co-signature → quorum
  promotion flow as user identities.
- **FR-002**: A device enrolment MUST record, as validator-attested facts: whether the
  device key is hardware-bound (non-exportable), and the device's zone. The device MUST
  NOT be able to alter these facts after enrolment; changing them requires a new quorum
  action.
- **FR-003**: Promoted device DIDs MUST appear in the trust bundle with their public key,
  zone, and hardware-bound status, verifiable offline by any bundle holder with zero
  network calls.
- **FR-004**: The system MUST offer three device-binding modes — Off, Required, and
  Hardware-bound-required — selectable by deployment configuration. Off MUST preserve
  current behaviour exactly.
- **FR-005**: In Required and Hardware-bound-required modes, login MUST demand, in
  addition to the existing user passkey ceremony, a proof of possession of an enrolled
  device's private key over a fresh server-issued challenge.
- **FR-006**: Device challenges MUST be single-use and time-limited; replayed or expired
  proofs MUST be rejected.
- **FR-007**: Sessions MUST record the DID of the device that created them.
- **FR-008**: In Required and Hardware-bound-required modes, every session refresh MUST
  include a fresh device proof, and the system MUST verify the proving device's DID
  equals the DID recorded in the session — rejecting mismatches regardless of token
  validity.
- **FR-009**: In Hardware-bound-required mode, the system MUST reject logins and
  refreshes from devices whose enrolment records hardware-bound = false.
- **FR-010**: Device eligibility MUST be evaluated against the current trust bundle on
  every login and refresh: a device that is absent, revoked, or expired in the bundle
  MUST be rejected, and an expired bundle MUST cause all device-bound operations to fail
  closed.
- **FR-011**: The system MUST resolve device → zone → privileges from bundle metadata at
  request time for privilege-gated actions; no separate device or zone registry may be
  consulted, and no privilege result may be cached across bundle refreshes.
- **FR-012**: A protected action MUST be able to declare a required privilege, and the
  system MUST deny the action when the session's device zone does not grant that
  privilege, independently of device-binding mode.
- **FR-013**: Device revocation MUST reuse the existing quorum revocation flow, taking
  effect no later than the expiry of the last bundle that listed the device as active.
- **FR-014**: Rejections MUST be observable and distinguishable: no device proof, unknown
  or inactive device, device/session mismatch, replayed or expired challenge, not
  hardware-bound, and privilege denied are distinct outcomes in logs and error responses.
- **FR-015**: Sessions created before a stricter mode was enabled MUST NOT survive under
  the stricter mode: at their next refresh they are rejected and the user must
  re-authenticate.
- **FR-016**: The client-side device key MUST be non-extractable by application code and
  MUST NOT depend on transport-layer client certificates (no mTLS requirement); the
  design MUST document where a future browser-native device-bound session standard
  (e.g. DBSC/DBSC(E)) would slot in once mature.
- **FR-017**: The device-key mechanism is split by mode: in Required mode the device key
  MAY be a silent, non-extractable software key (proofs need no user gesture); in
  Hardware-bound-required mode the device key MUST be held by a hardware-backed platform
  authenticator, so each proof involves a user-verification gesture. A device enrolled
  with a software key MUST NOT satisfy Hardware-bound-required, matching FR-009.
- **FR-018**: In Required and Hardware-bound-required modes, privilege-gated protected
  actions MUST additionally carry a fresh device proof from the session's recorded
  device, verified per request with the same single-use challenge semantics as FR-006;
  a valid session token without a matching device proof MUST be denied the action.
  Ordinary authenticated endpoints (no declared privilege) require only the session
  token, as today.

### Key Entities

- **Device Identity**: A DID representing a physical device, carrying a device public
  key; enrolled, promoted, listed in bundles, and revocable exactly like user identities.
- **Device Enrolment Facts**: Validator-attested metadata fixed at enrolment — hardware
  binding status and zone — carried in the bundle record, never self-asserted at runtime.
- **Device Challenge**: A single-use, time-limited value issued by the service, signed by
  the device key to prove possession at login and refresh.
- **Device-Bound Session**: The existing session extended with the DID of the device that
  created it; refresh validity now depends on matching device proof.
- **Zone → Privilege mapping**: Deployment policy resolving a device's zone to a set of
  named privileges, evaluated fresh per request from bundle metadata.
- **Binding Mode**: Deployment-level enforcement setting — Off, Required, or
  Hardware-bound-required.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: With binding required, 100% of refresh attempts and privilege-gated action
  attempts using tokens copied to a different device are rejected in testing, while the
  originating device continues to refresh and act successfully.
- **SC-002**: A revoked device can no longer log in or refresh within one bundle-expiry
  window of the revocation, with zero manual intervention at the service.
- **SC-003**: A device's identity, zone, and hardware-binding status can be verified by
  any bundle holder with zero network calls.
- **SC-004**: With binding mode Off, the entire existing test suite and demo flows pass
  unchanged.
- **SC-005**: A demo user can enroll a device, complete a device-bound login, and perform
  a privilege-gated action in under five minutes using the provided demo tooling.
- **SC-006**: A zone reassignment published in a new bundle is reflected in
  privilege-gated decisions on the first request after the service refreshes its bundle,
  without any user re-authenticating.
- **SC-007**: Every distinct rejection reason in FR-014 is observable in the demo (logs
  or error payloads) and covered by at least one automated test.

## Assumptions

- **Users and devices are independent identities**: any enrolled user may start a session
  from any enrolled, active device; there is no user↔device pairing in this feature.
  What a session may *do* is governed by the device's zone (the workstation model ported
  from device-id-poc). Pairing could be layered on later without changing this design.
- **Device identities reuse the existing credential shape** (DID + keypair within the
  already-supported algorithm set), so no new credential class is introduced — keeping
  the feature inside the constitution's Minimal Credential Surface principle.
- **Hardware-binding attestation depth is enrolment-time policy**: for this prototype,
  validators record the hardware-bound fact based on enrolment evidence presented to them
  (as device-id-poc's registry did); cryptographic attestation verification (e.g. TPM key
  attestation, platform authenticator attestation) is a documented production upgrade,
  not a prototype requirement.
- **Zone → privilege mappings are deployment configuration** at the service, while the
  zone itself travels in the bundle; a small fixed demo catalog of privileges is
  sufficient (mirroring device-id-poc's three-privilege demo).
- **Propagation latency**: "instant-effect" policy resolution means "on the next request
  after the service's bundle refresh"; the bundle refresh interval and expiry window
  remain the deployment-documented bounds, per the existing revocation policy.
- **Hardware-bound mode accepts gesture friction**: deployments selecting
  Hardware-bound-required accept a user-verification gesture at every login, refresh,
  and privilege-gated action; for privileged operations this acts as a deliberate
  confirmation step. Session lifetime and refresh cadence should be tuned so routine
  prompts stay infrequent (per clarifications 2026-07-04).
- **Existing session-hardening work is in place**: this feature builds on the current
  WebAuthn checks, pinned-validator bundle verification, and fail-closed bundle expiry
  already merged.
