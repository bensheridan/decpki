# decpki — Decentralized PKI Prototype

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

Offline-capable identity verification using a multi-validator trust bundle instead of a Certificate Authority.

Clients verify service identities with **zero network calls** — a signed CBOR file replaces the CA.

## How it works

1. A 3-node validator quorum maintains an append-only identity log
2. Validators co-sign a **trust bundle** — a CBOR snapshot of all active identities with SHA-256 Merkle inclusion proofs
3. Clients verify any identity against the bundle using only local computation (no OCSP, no CRL, no live chain query)
4. Bundle expiry defines the maximum revocation lag (default 24 hours)
5. Users register a FIDO2 passkey → validators co-sign the enrolment → the identity enters the bundle
6. Users log in via WebAuthn assertion → BFF verifies against bundle → issues a JWT session token
7. Session token is used to access protected resources (e.g. `GET /api/me`)
8. Users can view and revoke active sessions per device — revocation is immediate (jti blocklist checked on every request)

See [decentralized-pki-design.md](decentralized-pki-design.md) for the full design rationale.

## Validator key pinning

Bundles embed the validator public keys alongside their signatures, so a verifier that
trusts the embedded keys would accept any self-consistent forged bundle. Every verifier
in the stack therefore supports pinning the expected validator keys, and only counts
signatures from pinned keys (deduplicated per validator) toward the quorum threshold:

- **BFF**: set `TRUSTED_VALIDATOR_KEYS` to comma-separated hex public keys
  (`start-demo.sh` extracts them from the `*.key.json` files automatically)
- **CLI**: `decpki verify --bundle bundle.cbor --did <did> --trusted-key alpha.key.json --trusted-key beta.key.json`
  (accepts hex strings or key-file paths)
- **Browser SDK**: pass `trustedValidatorKeys: ["<hex>", ...]` to the `DecPKIClient`
  config; the service worker enforces it on every bundle sync

The quorum threshold is also read from the bundle, so a forged bundle could declare
`threshold: 0` and carry no signatures at all. Every verifier therefore requires at
least `max(bundle.threshold, min_quorum)` valid signatures, where `min_quorum` is
supplied by the client and defaults to 1. Set it to the real validator quorum:
`decpki verify ... --min-quorum 3`, `verify(..., min_quorum=3)` from Python, or
`new DecPKIClient({ ..., minQuorum: 3 })` in the browser.

Without pinning, all three fall back to trusting the embedded keys (prototype mode);
the BFF logs a warning at startup when this is the case.

## Device binding

The WebAuthn credential itself is hardware-bound: platform authenticators keep the
private key in the TPM (Windows Hello) or the Secure Enclave (Touch ID on macOS), and
it cannot be exported. Set `REQUIRE_DEVICE_BOUND=1` on the BFF to reject synced
(backup-eligible) passkeys at enrolment, so only device-bound credentials are accepted.

The session and refresh tokens issued after login are still bearer tokens, however —
they are not bound to the device that logged in. **Device Bound Session Credentials
(DBSC)** is the emerging web standard that closes this gap: the browser generates a
non-exportable key in the TPM / platform keystore and periodically proves possession
of it to keep the session alive, making stolen session cookies useless off-device. It
is currently shipping behind Chrome origin trials and is not yet cross-browser, so this
prototype does not implement it — but the `/login/refresh` endpoint is the natural
place to adopt it (or a DPoP-style proof-of-possession scheme) once it stabilises. See
the [DBSC explainer](https://github.com/w3c/webappsec-dbsc) and
[Chrome's DBSC documentation](https://developer.chrome.com/docs/web-platform/device-bound-session-credentials).

## Device identity (feature 011)

Devices are enrolled as **first-class identities in the trust bundle** — their own DID
plus a device key — through the same validator quorum that co-signs user identities. The
enrolment records two validator-attested facts in the record metadata: the device's
**zone** (a policy label) and whether its key is **hardware-bound**. There is no separate
device registry: the quorum-signed bundle is the single source of device truth, verified
offline like any other identity.

Sessions then **bind to the enrolled device**. Set `DEVICE_BINDING_MODE` on the BFF:

- `off` (default) — current behaviour, unchanged.
- `required` — login, refresh, and privilege-gated actions each require a fresh
  proof-of-possession of an enrolled device key. The client holds a non-extractable
  WebCrypto key (silent proofs). A session minted on device A cannot be refreshed or used
  for a privileged action from device B, even with copied tokens — so stolen bearer tokens
  are useless off-device.
- `hardware` — as `required`, but the device must be enrolled `hardware_bound` and prove
  possession via a platform authenticator (TPM / Secure Enclave), so each proof carries a
  user-verification gesture.

Privilege-gated actions (`POST /api/privileged-action`) resolve the device's zone →
privileges fresh from the bundle on every request (zone→privilege map in
[`bff/zones.json`](bff/zones.json)), so a re-published zone change or a quorum revocation
takes effect on the next request, fail closed when the bundle expires. Enroll a device
from the [device demo page](browser/demo/device.html) and promote it with
`scripts/enrol-device.sh <request-id> --zone <ZoneName>`. Full spec, plan, and validation
walkthrough live in [specs/011-device-identity/](specs/011-device-identity/).

This is the productionised, decentralized form of the mTLS/TPM workstation-identity POC
(`device-id-poc`): the same "credential must match the claim" and hardware-origin-gating
lessons, but with device identity anchored in the quorum-signed bundle rather than a local
certificate registry, and no mTLS dependency. When DBSC(E) matures it slots in where the
software-key proof flow sits today.

## Quickstart

**Requirements**: Python 3.11+, Node.js 18+

```bash
# Install Python package and BFF dependencies
pip install -e .
pip install -r bff/requirements.txt

# Install browser demo dependencies
cd browser && pnpm install && cd ..

# One-time: generate validator keypairs + trust bundle
bash scripts/setup-validators.sh

# Start BFF (port 8000) + demo server (port 3000)
bash scripts/start-demo.sh
```

Open [http://localhost:3000/register.html](http://localhost:3000/register.html) to register a passkey identity.

After registering, promote the enrolment with:

```bash
bash scripts/promote-enrolment.sh <request-id>
```

Then log in at [http://localhost:3000/login.html](http://localhost:3000/login.html).

<details>
<summary>Manual steps (without scripts)</summary>

### 1. Generate validator keypairs

```bash
decpki keygen --name alpha
decpki keygen --name beta
decpki keygen --name gamma
```

### 2. Register an identity

```bash
# Generate a keypair for the service
PUBKEY=$(python3 -c "
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import binascii
k = Ed25519PrivateKey.generate()
print(binascii.hexlify(k.public_key().public_bytes_raw()).decode())
")

decpki register \
  --did did:local:payments-svc \
  --pubkey $PUBKEY \
  --validator alpha.key.json \
  --validator beta.key.json \
  --meta env=prod
```

### 3. Generate a signed trust bundle

```bash
decpki bundle \
  --validator alpha.key.json \
  --validator beta.key.json \
  --grace 24h \
  --out bundle.cbor
```

### 4. Verify offline

```bash
decpki verify --bundle bundle.cbor --did did:local:payments-svc
# VALID: did:local:payments-svc is a trusted identity
```

No network required. The bundle file is the only input.

</details>

## FIDO2 Registration (Passkeys)

Users can register a passkey (hardware-backed credential) and enrol it into the trust chain via a BFF + validator co-signing pipeline. Once enrolled, the identity verifies offline like any other.

See [specs/004-fido2-registration/quickstart.md](specs/004-fido2-registration/quickstart.md) for full step-by-step scenarios including:

- New user registration via browser passkey prompt
- Adding a second device to an existing DID
- Algorithm enforcement (ed25519 only — non-ed25519 credentials rejected at the BFF)
- Expired request handling
- Duplicate credential rejection

**Quick version**:

```bash
# 1. Start both servers
bash scripts/start-demo.sh

# 2. Open http://localhost:3000/register.html — click Register, authenticate with biometric/PIN
#    Note the Request ID shown on screen

# 3. Promote the enrolment (new terminal)
bash scripts/promote-enrolment.sh <request-id>

# 4. Log in at http://localhost:3000/login.html
```

See [browser/README.md](browser/README.md) for the `DecPKIRegistration` JS API.

## FIDO2 Login (BFF Session Issuance)

After registering a passkey, users can log in via a WebAuthn assertion. The BFF verifies the signature against the enrolled public key, checks the DID is active in the current trust bundle, and issues a short-lived JWT session token plus a longer-lived refresh token.

See [specs/005-bff-session-issuance/quickstart.md](specs/005-bff-session-issuance/quickstart.md) for end-to-end scenarios including silent refresh, revoked DID rejection, and logout.

**Quick version** (requires Feature 004 completed — a promoted DID exists):

```bash
# 1. Start the BFF with a session secret
cd bff
SESSION_SECRET=your-secret-at-least-32-chars uvicorn main:app --port 8000

# 2. Start the browser demo server
cd browser && BUNDLE_PATH=/tmp/bundle.cbor node demo/server.mjs

# 3. Open http://localhost:3000/login.html
#    Enter the DID from registration — click Log In — authenticate with biometric/PIN
#    Click "Call Protected Endpoint" → GET /login/verify → HTTP 200 with DID in response

# 4. Click Log Out — subsequent refresh token use returns 401
```

See [browser/README.md](browser/README.md) for the `DecPKISession` JS API.

## Session Management

After logging in, users can view and revoke active sessions from `sessions.html`. Each session corresponds to a login on a specific device. Revoking a session invalidates its JWT immediately (server-side jti blocklist) — no wait for token expiry.

Users can also initiate a second passkey enrolment for their existing DID from the session management page (equivalent to the Feature 004 **Add Credential** flow).

See [specs/007-session-management/quickstart.md](specs/007-session-management/quickstart.md) for end-to-end validation scenarios.

**Quick version** (requires Feature 005 completed — a logged-in session):

```bash
# 1. Start the BFF
SESSION_SECRET=your-secret-at-least-32-chars uvicorn main:app --port 8000

# 2. Start the browser demo server
cd browser && BUNDLE_PATH=/tmp/bundle.cbor node demo/server.mjs

# 3. Log in at http://localhost:3000/login.html
# 4. Open http://localhost:3000/sessions.html
#    — See active sessions; current session is marked "This device"
#    — Click Revoke on another session to invalidate it immediately
#    — Click Add New Device to enrol a second passkey for the same DID
```

## BFF configuration

The BFF is configured entirely via environment variables:

| Variable | Default | Description |
|---|---|---|
| `SESSION_SECRET` | *(required)* | HS256 signing key — minimum 32 characters |
| `SESSION_LIFETIME_SECONDS` | `900` | JWT session token lifetime (15 min) |
| `REFRESH_LIFETIME_SECONDS` | `604800` | Refresh token lifetime (7 days) |
| `BFF_STORE_PATH` | `/tmp/decpki-bff.db` | SQLite database path — see below |
| `BUNDLE_PATH` | `/tmp/bundle.cbor` | Trust bundle CBOR file |
| `ENROLMENT_DIR` | `/tmp/decpki-enrolments` | Enrolment request directory |

### Persistent session store (SQLite)

The BFF stores all session state — refresh tokens, JTI blocklist, and login challenges — in a
SQLite database so sessions survive process restarts.

**Default location**: `/tmp/decpki-bff.db`

```bash
# Use the default path
SESSION_SECRET=... uvicorn main:app --port 8000

# Use a custom path (e.g. inside the project for easier inspection)
BFF_STORE_PATH=./bff-sessions.db SESSION_SECRET=... uvicorn main:app --port 8000

# Disable persistence (in-memory only — state lost on restart)
BFF_STORE_PATH=:memory: SESSION_SECRET=... uvicorn main:app --port 8000
```

The database is created automatically on first start. You can delete it at any time to wipe all
active sessions (all users will need to log in again). The file is a standard SQLite database and
can be inspected with any SQLite client:

```bash
sqlite3 /tmp/decpki-bff.db ".tables"
# challenges  jti_blocklist  refresh_tokens

sqlite3 /tmp/decpki-bff.db "SELECT session_id, did, datetime(issued_at,'unixepoch') FROM refresh_tokens;"
```

## CLI reference

| Command | Description |
|---------|-------------|
| `decpki keygen --name <name>` | Generate a validator keypair |
| `decpki register --did <did> --pubkey <hex> --validator <key.json> ...` | Register an identity (manual) |
| `decpki enrol-sign --request <file> --validator <key.json>` | Co-sign a FIDO2 enrolment request |
| `decpki enrol-promote --request <file> --threshold <n>` | Promote a fully signed enrolment to the ledger |
| `decpki enrol-revoke --did <did> --validator <key.json> ...` | Revoke an identity credential |
| `decpki bundle --validator <key.json> ... --grace <24h\|7d\|3600s>` | Generate a signed bundle |
| `decpki verify --bundle <file> --did <did>` | Verify a DID (offline) |
| `decpki inspect --bundle <file>` | Print bundle contents |

### Verify exit codes

| Code | Meaning |
|------|---------|
| 0 | Valid |
| 4 | DID not found in bundle |
| 5 | Bundle expired |
| 6 | Signature tampered |
| 7 | Merkle proof invalid |
| 8 | Quorum not met (too few signatures) |

## Python API

```python
from decpki import verify, generate_bundle, register_identity, Outcome

result = verify("bundle.cbor", "did:local:payments-svc")
if result.outcome == Outcome.VALID:
    print("trusted:", result.record.did)
```

See [specs/001-bundle-format-validator-quorum/contracts/python-api-contract.md](specs/001-bundle-format-validator-quorum/contracts/python-api-contract.md) for the full API.

## Trust model

- Bundle requires **2-of-3 validator signatures** to be accepted by clients
- Identities use **W3C DID** format (`did:local:<id>`) + **ed25519** keypairs
- Merkle proofs use **SHA-256**; verification is pure arithmetic — no external calls
- Revocation is handled by issuing a new bundle that omits revoked identities (Option B)

## Demo

See the offline guarantee in action with two Docker containers — one that generates a trust bundle, and one that verifies an identity with the network physically cut.

**Prerequisites**: Docker Engine with Compose V2

```bash
# Standard demo (24-hour bundle) — exits 0
./demo.sh

# Expiry demo (30-second bundle, shows EXPIRED after grace lapses) — exits 5
./demo.sh --short-expiry

# Skip image rebuild on subsequent runs
./demo.sh --no-build
```

The server container generates a 3-node quorum, registers `did:local:demo-server`, signs a bundle, and exits. The orchestrator cuts the network. The client verifies with zero network calls.

See [specs/002-docker-compose-offline-demo/quickstart.md](specs/002-docker-compose-offline-demo/quickstart.md) for full validation scenarios.

## Running tests

```bash
pip install pytest
pytest
```

56 BFF tests plus unit, integration, and contract tests covering Merkle tree, models, CBOR, enrolment, session management, and cross-restart persistence.

## Project layout

```
src/decpki/       # Library: models, merkle, bundle, quorum, verify
cli/              # CLI entry point (click) + enrolment commands
bff/              # FIDO2 BFF (FastAPI) — enrolment + login/session
  session.py      # JWT issue/verify, refresh tokens, login challenges
  bundle_cache.py # Background bundle loader + DID lookup
browser/          # Browser offline client (Service Worker + IndexedDB)
  src/session.js  # DecPKISession — login, refresh, logout
tests/            # unit/, integration/, contract/
specs/            # Design documents, data model, contracts, quickstarts
  001-bundle-format-validator-quorum/
  002-docker-compose-offline-demo/
  003-browser-offline-client/
  004-fido2-registration/
  005-bff-session-issuance/
```

## Status

Prototype — eight features implemented:

| Feature | Description |
|---------|-------------|
| [001](specs/001-bundle-format-validator-quorum/) | Bundle format, validator quorum, Python CLI |
| [002](specs/002-docker-compose-offline-demo/) | Docker Compose offline demo |
| [003](specs/003-browser-offline-client/) | Browser offline client (Service Worker + IndexedDB) |
| [004](specs/004-fido2-registration/) | FIDO2 passkey registration + chain enrolment |
| [005](specs/005-bff-session-issuance/) | FIDO2 login — JWT session tokens, silent refresh, logout |
| [006](specs/006-protected-resource-demo/) | Protected resource demo — `GET /api/me` closes the register → login → access loop |
| [007](specs/007-session-management/) | Session management — list active sessions, per-device revocation, add new passkey |
| [008](specs/008-bff-persistent-storage/) | Persistent BFF storage — SQLite-backed sessions survive process restarts |

Open problems (FIPS compliance, production networking, HSM key storage) are documented in [decentralized-pki-design.md](decentralized-pki-design.md).
