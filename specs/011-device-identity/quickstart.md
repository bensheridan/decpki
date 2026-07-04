# Quickstart Validation: Device Identity & Device-Bound Sessions

**Feature**: 011-device-identity | **Contract**: [contracts/bff-device-endpoints.md](contracts/bff-device-endpoints.md)

Prerequisites: repo installed per the top-level README quickstart (validators generated,
demo running via `scripts/start-demo.sh`). Modes are switched with the
`DEVICE_BINDING_MODE` env var (`off` default / `required` / `hardware`).

## US1 — Enroll a device (P1)

1. From the demo page (or curl), start a device enrolment (`kind=device`, software
   path), submitting a fresh public key.
2. Promote it: `scripts/enrol-device.sh <request-id> --zone HighSecurityZone`
   (signs with 2 validators, registers with `--meta type=device zone=…
   hardware_bound=false`, regenerates the bundle).
3. **Expect**: `decpki verify --bundle $BUNDLE_PATH --did <device-did> --trusted-key
   alpha.key.json --trusted-key beta.key.json` → `VALID`, and `inspect` shows
   `type=device`, the zone, and `hardware_bound`.
4. Negative: with only 1 validator signature, the DID must not appear in the bundle.

## US2 — Device-bound login and refresh (P2)

1. `DEVICE_BINDING_MODE=required` restart the BFF.
2. Log in from the enrolled browser profile (user passkey + silent device proof).
   **Expect**: login succeeds; `/api/me` shows the `device` block; session listing
   shows `device_did`.
3. Copy `decpki_session`/`decpki_refresh` localStorage values to a second browser
   profile (no device key). Attempt refresh.
   **Expect**: `403 device proof required` — token theft is dead off-device (SC-001).
4. Enroll a second device DID in the other profile; attempt refresh with the copied
   tokens but the second device's proof.
   **Expect**: `403 device does not match session` (the cross-check).
5. Replay a captured proof. **Expect**: `401 challenge expired or already used`.

## US3 — Modes and privileges (P3)

1. Mode `off`: run the entire existing test suite and demo login.
   **Expect**: everything passes unchanged (SC-004).
2. Mode `required`, software-key device: `POST /api/privileged-action` with
   `"View Cardholder PII"` (zone grants it) → `200`; with `"Override Door"` from a
   LowSecurityZone device → `403 privilege denied`.
3. Same session token used for a privileged action with no/foreign device proof →
   `403` even though the token is valid (spec US3 scenario 5).
4. Mode `hardware`, software-key device → `403 device not hardware-bound`; a
   platform-authenticator device (gesture per proof) → `200`.
5. Reassign the device's zone (revoke + re-register with new zone, regen bundle).
   **Expect**: next privileged action reflects the new zone without re-login (SC-006).

## US4 — Revocation, fail closed (P4)

1. `decpki revoke` the device DID (quorum), regenerate the bundle, wait one refresh
   interval. **Expect**: next refresh from that device → `403 unknown or inactive
   device`.
2. Let the bundle expire (or point `BUNDLE_PATH` at an expired one).
   **Expect**: all device-bound logins/refreshes refused until a fresh bundle loads.

## Automated gates

- `python3 -m pytest bff/tests tests` — includes new `test_device_*` files; every
  FR-014 rejection reason has at least one test (SC-007).
- `pnpm -C browser test` — includes `device.test.js`.
- Full pre-existing suites pass with zero modifications in mode `off` (SC-004).
