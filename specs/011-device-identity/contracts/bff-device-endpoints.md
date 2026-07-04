# Contract: BFF Device Endpoints

**Feature**: 011-device-identity | **Data model**: [../data-model.md](../data-model.md)

All endpoints are JSON over HTTP on the existing BFF. Behaviour below applies in modes
`required`/`hardware`; in mode `off` the new fields are ignored and legacy behaviour is
byte-compatible (SC-004). Every 4xx body is `{"error": "<reason>"}` with the distinct
reasons of FR-014.

## POST /enrolment/start?kind=device

Begin device enrolment. Response as existing enrolment start, plus
`"request_kind": "device"`. For the hardware path the response is WebAuthn
registration options (platform attachment); for the software path the client skips
WebAuthn and will submit a raw public key.

## POST /enrolment/submit  (device variant)

Request adds: `"request_kind": "device"`, and either
`"public_key_hex" + "algorithm"` (software) or the WebAuthn `credential` (hardware —
BE flag MUST be 0, else `422 synced credential not accepted for device enrolment`).
Response: enrolment request id/status as today. Promotion happens out-of-band via
`scripts/enrol-device.sh` (quorum + `--meta type=device zone=<z> hardware_bound=<b>` +
bundle regen).

## POST /device/challenge

Request: `{"purpose": "login" | "refresh" | "action", "device_did": "<did>"?}`
(`device_did` optional for `login`).
Response `200`: `{"challenge": "<hex>", "expires_at": <unix>}` — single-use, 60s TTL.

## POST /login/complete  (extended)

Request adds optional `"device_proof"` (see Device Proof in data-model.md).
- mode `off`: field ignored.
- mode `required`/`hardware`: MISSING proof → `403 device proof required`; unknown or
  inactive DID / expired bundle → `403 unknown or inactive device` (fail closed);
  invalid signature or challenge → `401 invalid device proof`; replayed/expired
  challenge → `401 challenge expired or already used`; mode `hardware` and
  (`hardware_bound=false` OR `kind != "webauthn"`) → `403 device not hardware-bound`.
Response adds `"device_did"`; session JWT carries `dev` claim; refresh token row
records `device_did`.

## POST /login/refresh  (extended)

Request adds `"device_proof"` with a fresh `refresh`-purpose challenge.
Additional check: proof `device_did` MUST equal the session's stored `device_did`,
else `403 device does not match session` (the cross-check; FR-008). Legacy sessions
(empty `device_did`) under binding modes → `403 device proof required` (FR-015).

## POST /api/privileged-action  (new)

Request: `{"required_privilege": "<name>", "device_proof": {…, purpose challenge:
"action"}}` + `Authorization: Bearer <session JWT>`.
Checks in order: session valid & not revoked (existing) → privilege name known, else
`400` → device proof valid AND proof DID == JWT `dev` claim, else the FR-014 reason →
device zone (bundle meta, fresh) grants privilege, else `403 privilege denied`.
Response `200`: `{"ok": true, "did": …, "device_did": …, "zone": …, "privilege": …}`.
Observability: one log line per decision with outcome + distinct reason.

## GET /api/me  (extended)

Response adds `"device": {"device_did", "zone", "hardware_bound"} | null` — display
only, resolved fresh from the bundle.

## Configuration

| name | values | default |
|---|---|---|
| `DEVICE_BINDING_MODE` | `off` / `required` / `hardware` | `off` |
| `bff/zones.json` | zone → [privileges] | demo catalog (3 privileges) |

## Production upgrades recorded (not implemented)

- HTTP request signing (method+path+body) instead of purpose-bound challenges.
- TPM / platform attestation verification at enrolment (today: BE-flag + validator judgment).
- **DBSC(E) slot** (FR-016/R9): the software-key challenge/proof flow is the shim for
  browser-native Device Bound Session Credentials; when DBSC(E) ships, `/device/challenge`
  + refresh proofs are replaced by the browser's DBSC refresh protocol, with the
  bundle-enrolled device DID carried via DBSC(E) enterprise attestation.
