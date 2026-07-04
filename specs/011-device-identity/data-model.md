# Data Model: Device Identity & Device-Bound Sessions

**Feature**: 011-device-identity | **Date**: 2026-07-04 | **Research**: [research.md](research.md)

## Device Identity (bundle record — existing `IdentityRecord`, new metadata convention)

No schema change. A device is an `IdentityRecord` whose `metadata` map contains:

| meta key | type | rule |
|---|---|---|
| `type` | string | MUST be `"device"` for device DIDs; absence ⇒ user/service identity (existing behaviour) |
| `zone` | string | REQUIRED for devices; set by the promoting administrator, validator-attested (FR-002) |
| `hardware_bound` | bool | REQUIRED for devices; derived at enrolment (WebAuthn BE=0 ⇒ eligible `true`; software key ⇒ `false`); immutable post-promotion — changes need a new quorum action |

**Validation**: BFF treats a DID as an eligible device iff it is active in the current
(unexpired) bundle AND `meta.type == "device"`. User DIDs can never satisfy a device
proof and vice versa. Record lifecycle (pending → promoted → in-bundle → revoked) is
unchanged from features 001/004.

## Device Enrolment Request (existing `EnrolmentRequest`, new request type)

| field | change |
|---|---|
| `request_type` | new value `"device"` alongside `"new"` / `"add_credential"` |
| `algorithm` | reused: `ed25519` or `es256` |
| `metadata` | carries `key_kind` (`"software"` \| `"webauthn"`), `backup_eligible`/`backup_state` (hardware path, from flags byte), requested zone (advisory only — final zone fixed at promotion) |

**Rule (FR-002/R7)**: `hardware_bound=true` may only be recorded when the enrolment was
the WebAuthn path with BE=0; a software-key enrolment is always `hardware_bound=false`.

## Device Challenge (new table in `SqliteSessionStore`)

```sql
CREATE TABLE IF NOT EXISTS device_challenges (
    challenge_hex TEXT PRIMARY KEY,   -- 32 random bytes, hex
    purpose       TEXT NOT NULL,      -- 'login' | 'refresh' | 'action'
    device_did    TEXT NOT NULL DEFAULT '',  -- bound at issue when known ('' = unbound, login)
    issued_at     INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL    -- issued_at + 60 (R4)
);
```

**Rules**: single-use (row deleted atomically on consume); expired rows rejected on
consume and pruned at startup; a proof presented against a challenge whose `purpose`
or bound `device_did` does not match the operation is rejected (FR-006, R3).

## Device Proof (wire shape, not persisted)

```json
{ "device_did": "did:local:device-…",
  "challenge": "<hex>",
  "kind": "sig" | "webauthn",
  "payload": { …signature fields per kind (see contract doc)… } }
```

**Verification**: `kind` must match the enrolled key kind; signature verifies against
the bundle record's public key; for `webauthn`, `verify_assertion` runs with
`require_uv=True`. Distinct rejection reasons per FR-014.

## Device-Bound Session (existing stores, extended)

| store | change |
|---|---|
| `refresh_tokens` | new column `device_did TEXT NOT NULL DEFAULT ''` |
| session JWT | new claim `dev` = device DID (`''`/absent in mode `off`) |
| `/api/sessions` listing | each session gains `device_did` for display |

**State rules (FR-008/FR-015)**: refresh in modes `required`/`hardware` MUST present a
proof whose DID equals `refresh_tokens.device_did`; a session with empty `device_did`
under a binding mode ≠ `off` is rejected at refresh (legacy-session fail-closed).

## Zone → Privilege map (new deployment config `bff/zones.json`)

```json
{ "HighSecurityZone": ["Override Door", "View Cardholder PII", "Configure Access Groups"],
  "LowSecurityZone":  ["View Cardholder PII"] }
```

Read fresh per request (R6). A zone absent from the map grants no privileges. A device
with no `zone` in the bundle grants no privileges.

## Binding Mode (deployment config)

`DEVICE_BINDING_MODE` ∈ {`off` (default), `required`, `hardware`} — read per request
(R8). `hardware` additionally requires the device record's `meta.hardware_bound == true`
AND proof `kind == "webauthn"` (FR-009/FR-017).

## Relationships

```text
IdentityRecord(type=device) 1 ──── * DeviceChallenge (via device_did, transient)
IdentityRecord(type=device) 1 ──── * refresh_tokens.device_did (sessions bound to device)
IdentityRecord(type=device).meta.zone ──→ zones.json ──→ privileges (per request)
User IdentityRecord * ──── * device sessions   (no pairing constraint — spec assumption)
```
