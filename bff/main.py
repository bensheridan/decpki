"""FIDO2 Enrolment BFF — FastAPI application.

Environment variables
---------------------
SESSION_SECRET          : HS256 signing key (required, min 32 chars)
SESSION_LIFETIME_SECONDS: JWT lifetime (default 900)
REFRESH_LIFETIME_SECONDS: refresh token lifetime (default 604800)
BFF_STORE_PATH          : SQLite database path (default /tmp/decpki-bff.db);
                          set to ':memory:' for a transient in-memory store
BUNDLE_PATH             : path to the trust bundle CBOR file
TRUSTED_VALIDATOR_KEYS  : comma-separated hex Ed25519 validator public keys pinned
                          for bundle quorum verification (unset = prototype mode,
                          trusts keys embedded in the bundle)
ENROLMENT_DIR           : enrolment request directory (default /tmp/decpki-enrolments)
RP_ID                   : WebAuthn relying party ID (default localhost)
ALLOWED_ORIGINS         : comma-separated origins accepted in clientDataJSON
                          (default http://localhost:3000,http://127.0.0.1:3000)
REQUIRE_USER_VERIFICATION: "1" to require the UV flag on login assertions (default 0)
REQUIRE_DEVICE_BOUND    : "1" to reject synced (backup-eligible) passkeys at
                          enrolment, allowing only device-bound credentials (default 0)
DEVICE_BINDING_MODE     : device-bound sessions (feature 011): "off" (default, current
                          behaviour), "required" (login/refresh/privileged actions need
                          a proof from an enrolled device), or "hardware" (additionally
                          the device must be enrolled hardware_bound with a WebAuthn
                          platform credential). Zone→privilege policy lives in zones.json.
"""
import base64
import hashlib
import json
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from jose import JWTError
from pydantic import BaseModel

import device as device_policy
from bundle_cache import BundleCache
from cose import extract_auth_data, extract_pubkey, parse_authenticator_data
from enrolment import DuplicateCredentialError, EnrolmentStore
from session import SessionStore, SqliteSessionStore, verify_assertion


_THRESHOLD = int(os.environ.get("THRESHOLD", "2"))
_RP_ID = os.environ.get("RP_ID", "localhost")
_RP_NAME = os.environ.get("RP_NAME", "DecPKI Prototype")
_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if o.strip()
]

_store: EnrolmentStore | None = None
_bundle_cache: BundleCache | None = None
_session_store: SqliteSessionStore | None = None
_challenges: dict[str, dict] = {}
_nonces: dict[str, dict] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _store, _bundle_cache, _session_store
    _store = EnrolmentStore(threshold=_THRESHOLD)
    _bundle_cache = BundleCache()
    _session_store = SqliteSessionStore()
    _bundle_cache.start()
    yield


app = FastAPI(title="DecPKI FIDO2 Enrolment BFF", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/")
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.b64decode(s)


@app.get("/")
def root():
    return {"service": "decpki-enrolment-bff", "version": "0.1.0"}


@app.post("/enrolment/start")
def start_registration(did: str | None = Query(default=None), kind: str | None = Query(default=None)):
    """Begin a WebAuthn registration ceremony (kind=device begins device enrolment)."""
    raw_challenge = secrets.token_bytes(32)
    challenge_b64 = _b64url(raw_challenge)

    if kind == "device":
        # Device enrolment (feature 011): the device DID is its own identity; the
        # WebAuthn options below serve the hardware path (platform authenticator,
        # UV required). The software path ignores them and submits a raw pubkey.
        pending_did = f"did:local:device-{uuid.uuid4()}"
        _challenges[pending_did] = {
            "raw": raw_challenge,
            "b64": challenge_b64,
            "pending_did": pending_did,
            "request_type": "device",
        }
        return {
            "challenge": challenge_b64,
            "rp": {"name": _RP_NAME, "id": _RP_ID},
            "user": {
                "id": _b64url(pending_did.encode()),
                "name": "device",
                "displayName": "Device",
            },
            "pubKeyCredParams": [{"type": "public-key", "alg": -8}, {"type": "public-key", "alg": -7}],
            "authenticatorSelection": {
                "authenticatorAttachment": "platform",
                "residentKey": "discouraged",
                "userVerification": "required",
            },
            "timeout": 60000,
            "attestation": "none",
            "request_kind": "device",
            "request_type": "device",
            "pending_did": pending_did,
        }

    if did is not None:
        req = _store.get(did) if _store else None
        promoted = None
        if _store:
            for r in _store.list_pending():
                if r.did == did and r.status == "promoted":
                    promoted = r
        if promoted is None:
            existing_dir = Path(os.environ.get("ENROLMENT_DIR", "/tmp/decpki-enrolments")) / "promoted"
            for p in existing_dir.glob("*.json"):
                try:
                    data = json.loads(p.read_text())
                    if data.get("did") == did:
                        promoted = data
                        break
                except Exception:
                    pass
        if promoted is None:
            raise HTTPException(status_code=404, detail=f"DID not found: {did}")

        nonce = _b64url(secrets.token_bytes(32))
        _nonces[did] = {"nonce": nonce, "expires_at": int(time.time()) + 60}
        pending_did = did
        owner_cred_id = (
            promoted.credential_id if hasattr(promoted, "credential_id")
            else promoted.get("credential_id", "")
        )

        _challenges[pending_did] = {
            "raw": raw_challenge,
            "b64": challenge_b64,
            "pending_did": pending_did,
            "request_type": "add_credential",
        }
        return {
            "challenge": challenge_b64,
            "rp": {"name": _RP_NAME, "id": _RP_ID},
            "user": {
                "id": _b64url(pending_did.encode()),
                "name": "user",
                "displayName": "User",
            },
            "pubKeyCredParams": [{"type": "public-key", "alg": -8}, {"type": "public-key", "alg": -7}],
            "timeout": 60000,
            "attestation": "none",
            "request_type": "add_credential",
            "pending_did": pending_did,
            "ownership_nonce": nonce,
            "ownership_allow_credentials": [{"type": "public-key", "id": owner_cred_id}],
        }

    pending_did = f"did:local:{uuid.uuid4()}"
    _challenges[pending_did] = {
        "raw": raw_challenge,
        "b64": challenge_b64,
        "pending_did": pending_did,
        "request_type": "new",
    }

    return {
        "challenge": challenge_b64,
        "rp": {"name": _RP_NAME, "id": _RP_ID},
        "user": {
            "id": _b64url(pending_did.encode()),
            "name": "user",
            "displayName": "User",
        },
        "pubKeyCredParams": [{"type": "public-key", "alg": -8}, {"type": "public-key", "alg": -7}],
        "timeout": 60000,
        "attestation": "none",
        "request_type": "new",
        "pending_did": pending_did,
    }


class SubmitRequest(BaseModel):
    pending_did: str
    credential: dict[str, Any] | None = None
    ownership_assertion: dict[str, Any] | None = None
    # Device enrolment (feature 011) — software-key path
    public_key_hex: str | None = None
    algorithm: str | None = None
    zone_hint: str | None = None


def _submit_device_enrolment(body: SubmitRequest, stored: dict):
    """Device enrolment (feature 011): software path (raw pubkey) or hardware path
    (platform WebAuthn credential, BE must be 0). hardware_bound is derived here,
    never asserted by the device at runtime."""
    if body.credential is not None:
        # Hardware path — a platform-authenticator credential for the device.
        client_data_json_b64 = body.credential.get("response", {}).get("clientDataJSON", "")
        try:
            client_data = json.loads(_b64url_decode(client_data_json_b64))
        except Exception as e:
            raise HTTPException(status_code=422, detail=f"Invalid clientDataJSON: {e}")
        if client_data.get("type") != "webauthn.create":
            raise HTTPException(status_code=422, detail="clientDataJSON type must be 'webauthn.create'")
        if client_data.get("origin") not in _ALLOWED_ORIGINS:
            raise HTTPException(status_code=422, detail="clientDataJSON origin is not an allowed origin.")
        if client_data.get("challenge", "") != stored["b64"]:
            raise HTTPException(status_code=422, detail="Challenge mismatch.")

        attestation_object_b64 = body.credential.get("response", {}).get("attestationObject", "")
        try:
            att_bytes = _b64url_decode(attestation_object_b64)
            public_key_hex, algorithm = extract_pubkey(att_bytes)
            auth_flags = parse_authenticator_data(extract_auth_data(att_bytes))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if auth_flags["rp_id_hash"] != hashlib.sha256(_RP_ID.encode()).digest():
            raise HTTPException(status_code=422, detail="authData rpIdHash does not match this relying party.")
        if not auth_flags["user_present"]:
            raise HTTPException(status_code=422, detail="authData UP flag not set — user presence is required.")
        if auth_flags["backup_eligible"]:
            raise HTTPException(
                status_code=422,
                detail="synced credential not accepted for device enrolment",
            )
        credential_id = body.credential.get("id", "")
        if not credential_id:
            raise HTTPException(status_code=422, detail="Missing credential id.")
        key_kind = "webauthn"
        hardware_bound = True
    else:
        # Software path — non-extractable WebCrypto key; silent proofs, never hardware-bound.
        public_key_hex = (body.public_key_hex or "").lower()
        algorithm = body.algorithm or "ed25519"
        if algorithm not in ("ed25519", "es256"):
            raise HTTPException(status_code=422, detail=f"Unsupported device key algorithm: {algorithm}")
        expected_len = 64 if algorithm == "ed25519" else 130
        try:
            bytes.fromhex(public_key_hex)
        except ValueError:
            raise HTTPException(status_code=422, detail="public_key_hex is not valid hex.")
        if len(public_key_hex) != expected_len:
            raise HTTPException(
                status_code=422,
                detail=f"public_key_hex must be {expected_len} hex chars for {algorithm}.",
            )
        credential_id = f"device-key:{public_key_hex[:32]}"
        key_kind = "software"
        hardware_bound = False

    try:
        req = _store.create(
            did=stored["pending_did"],
            public_key_hex=public_key_hex,
            credential_id=credential_id,
            request_type="device",
            metadata={
                "type": "device",
                "key_kind": key_kind,
                "hardware_bound": hardware_bound,
                "zone_hint": body.zone_hint or "",
            },
            algorithm=algorithm,
        )
    except DuplicateCredentialError:
        raise HTTPException(status_code=409, detail="Credential ID already registered.")

    return {
        "request_id": req.id,
        "did": req.did,
        "status": req.status,
        "signatures_collected": len(req.signatures),
        "threshold": req.threshold,
        "expires_at": req.expires_at,
        "key_kind": key_kind,
        "hardware_bound": hardware_bound,
    }


@app.post("/enrolment/submit", status_code=201)
def submit_registration(body: SubmitRequest):
    """Submit a WebAuthn credential for enrolment."""
    pending_did = body.pending_did
    stored = _challenges.pop(pending_did, None)
    if stored is None:
        raise HTTPException(status_code=422, detail="Unknown or expired challenge for this DID.")

    if stored["request_type"] == "device":
        return _submit_device_enrolment(body, stored)

    if body.credential is None:
        raise HTTPException(status_code=422, detail="Missing credential.")

    client_data_json_b64 = (
        body.credential.get("response", {}).get("clientDataJSON", "")
    )
    try:
        client_data = json.loads(_b64url_decode(client_data_json_b64))
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid clientDataJSON: {e}")

    if client_data.get("type") != "webauthn.create":
        raise HTTPException(status_code=422, detail="clientDataJSON type must be 'webauthn.create'")

    if client_data.get("origin") not in _ALLOWED_ORIGINS:
        raise HTTPException(status_code=422, detail="clientDataJSON origin is not an allowed origin.")

    recv_challenge = client_data.get("challenge", "")
    if recv_challenge != stored["b64"]:
        raise HTTPException(status_code=422, detail="Challenge mismatch.")

    attestation_object_b64 = body.credential.get("response", {}).get("attestationObject", "")
    try:
        att_bytes = _b64url_decode(attestation_object_b64)
        public_key_hex, algorithm = extract_pubkey(att_bytes)
        auth_flags = parse_authenticator_data(extract_auth_data(att_bytes))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if auth_flags["rp_id_hash"] != hashlib.sha256(_RP_ID.encode()).digest():
        raise HTTPException(status_code=422, detail="authData rpIdHash does not match this relying party.")

    if not auth_flags["user_present"]:
        raise HTTPException(status_code=422, detail="authData UP flag not set — user presence is required.")

    if os.environ.get("REQUIRE_DEVICE_BOUND", "0") == "1" and auth_flags["backup_eligible"]:
        raise HTTPException(
            status_code=422,
            detail="Synced (backup-eligible) passkeys are not accepted; use a device-bound credential.",
        )

    credential_id = body.credential.get("id", "")
    if not credential_id:
        raise HTTPException(status_code=422, detail="Missing credential id.")

    if stored["request_type"] == "add_credential":
        if body.ownership_assertion is None:
            raise HTTPException(status_code=422, detail="Ownership proof required for add_credential flow.")
        nonce_entry = _nonces.pop(pending_did, None)
        if nonce_entry is None or int(time.time()) > nonce_entry["expires_at"]:
            raise HTTPException(status_code=422, detail="Ownership nonce expired or not found.")
        enrolment = _find_promoted_enrolment(pending_did)
        if enrolment is None:
            raise HTTPException(status_code=404, detail=f"DID not found: {pending_did}")
        ownership_response = body.ownership_assertion.get("response", {})
        ownership_ok = verify_assertion(
            authenticator_data_b64=ownership_response.get("authenticatorData", ""),
            client_data_json_b64=ownership_response.get("clientDataJSON", ""),
            signature_b64=ownership_response.get("signature", ""),
            public_key_hex=enrolment.get("public_key_hex", ""),
            expected_challenge_hex=_b64url_decode(nonce_entry["nonce"]).hex(),
            algorithm=enrolment.get("algorithm", "ed25519"),
            expected_origins=_ALLOWED_ORIGINS,
            expected_rp_id=_RP_ID,
        )
        if not ownership_ok:
            raise HTTPException(status_code=422, detail="Ownership proof verification failed.")

    try:
        req = _store.create(
            did=pending_did,
            public_key_hex=public_key_hex,
            credential_id=credential_id,
            public_key_cose_b64=attestation_object_b64[:100],
            request_type=stored["request_type"],
            existing_did=pending_did if stored["request_type"] == "add_credential" else None,
            metadata={
                "user_agent": "",
                "backup_eligible": auth_flags["backup_eligible"],
                "backup_state": auth_flags["backup_state"],
            },
            algorithm=algorithm,
        )
    except DuplicateCredentialError as e:
        raise HTTPException(status_code=409, detail="Credential ID already registered.")

    return {
        "request_id": req.id,
        "did": req.did,
        "status": req.status,
        "signatures_collected": len(req.signatures),
        "threshold": req.threshold,
        "expires_at": req.expires_at,
    }


@app.get("/enrolment/")
def list_requests():
    """List all pending enrolment requests."""
    requests = _store.list_pending()
    return [
        {
            "request_id": r.id,
            "did": r.did,
            "status": r.status,
            "signatures_collected": len(r.signatures),
            "threshold": r.threshold,
            "submitted_at": r.submitted_at,
            "expires_at": r.expires_at,
        }
        for r in requests
    ]


@app.get("/enrolment/{request_id}")
def get_request(request_id: str):
    """Get status of an enrolment request."""
    req = _store.get(request_id)
    if req is None:
        raise HTTPException(status_code=404, detail=f"Request not found: {request_id}")
    return {
        "request_id": req.id,
        "did": req.did,
        "status": req.status,
        "signatures_collected": len(req.signatures),
        "threshold": req.threshold,
        "expires_at": req.expires_at,
    }


# ── Login endpoints (Feature 005) ─────────────────────────────────────────────

def _find_promoted_enrolment(did: str) -> dict | None:
    """Scan promoted enrolments directory for a given DID."""
    promoted_dir = Path(os.environ.get("ENROLMENT_DIR", "/tmp/decpki-enrolments")) / "promoted"
    if not promoted_dir.exists():
        return None
    for p in promoted_dir.glob("*.json"):
        try:
            data = json.loads(p.read_text())
            if data.get("did") == did:
                return data
        except Exception:
            pass
    return None


class LoginStartRequest(BaseModel):
    did: str


class LoginCompleteRequest(BaseModel):
    did: str
    assertion: dict[str, Any]
    device_proof: dict[str, Any] | None = None


class LoginRefreshRequest(BaseModel):
    refresh_token: str
    device_proof: dict[str, Any] | None = None


class DeviceChallengeRequest(BaseModel):
    purpose: str
    device_did: str | None = None


def _device_error_status(reason: str) -> int:
    """Contract mapping: crypto/replay failures are 401; policy failures are 403."""
    if reason in (device_policy.REASON_INVALID_PROOF, device_policy.REASON_CHALLENGE_USED):
        return 401
    return 403


@app.post("/device/challenge")
def device_challenge(body: DeviceChallengeRequest):
    """Issue a single-use, 60s device challenge for login/refresh/action proofs."""
    if body.purpose not in ("login", "refresh", "action"):
        raise HTTPException(status_code=422, detail=f"Unknown challenge purpose: {body.purpose}")
    challenge_hex = _session_store.create_device_challenge(body.purpose, body.device_did or "")
    return {"challenge": challenge_hex, "expires_at": int(time.time()) + 60}


class LoginLogoutRequest(BaseModel):
    refresh_token: str


@app.post("/login/start")
def login_start(body: LoginStartRequest):
    """Initiate a WebAuthn authentication ceremony."""
    enrolment = _find_promoted_enrolment(body.did)
    if enrolment is None:
        raise HTTPException(status_code=404, detail=f"DID not found: {body.did}")

    credential_id = enrolment.get("credential_id", "")
    public_key_hex = enrolment.get("public_key_hex", "")
    algorithm = enrolment.get("algorithm", "ed25519")

    challenge_hex = _session_store.create_challenge(body.did, credential_id, public_key_hex, algorithm=algorithm)
    challenge_b64 = _b64url(bytes.fromhex(challenge_hex))

    return {
        "challenge": challenge_b64,
        "allow_credentials": [{"type": "public-key", "id": credential_id}],
        "user_verification": "preferred",
        "timeout": 60000,
    }


@app.post("/login/complete")
def login_complete(body: LoginCompleteRequest):
    """Verify WebAuthn assertion and issue session + refresh tokens."""
    response = body.assertion.get("response", {})
    client_data_json_b64 = response.get("clientDataJSON", "")

    try:
        client_data = json.loads(_b64url_decode(client_data_json_b64))
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid clientDataJSON: {e}")

    recv_challenge_b64 = client_data.get("challenge", "")
    try:
        challenge_hex = _b64url_decode(recv_challenge_b64).hex()
    except Exception:
        raise HTTPException(status_code=422, detail="Cannot decode challenge from clientDataJSON")

    challenge_entry = _session_store.consume_challenge(challenge_hex)
    if challenge_entry is None:
        raise HTTPException(status_code=401, detail="Challenge expired or not found")

    if challenge_entry["did"] != body.did:
        raise HTTPException(status_code=401, detail="DID mismatch")

    ok = verify_assertion(
        authenticator_data_b64=response.get("authenticatorData", ""),
        client_data_json_b64=client_data_json_b64,
        signature_b64=response.get("signature", ""),
        public_key_hex=challenge_entry["public_key_hex"],
        expected_challenge_hex=challenge_hex,
        algorithm=challenge_entry.get("algorithm", "ed25519"),
        expected_origins=_ALLOWED_ORIGINS,
        expected_rp_id=_RP_ID,
        require_uv=os.environ.get("REQUIRE_USER_VERIFICATION", "0") == "1",
    )
    if not ok:
        raise HTTPException(status_code=401, detail="Assertion signature verification failed")

    if not _bundle_cache.is_did_active(body.did):
        raise HTTPException(status_code=401, detail="DID not active in trust bundle")

    # Device binding (feature 011): under required/hardware modes the login must
    # also prove possession of an enrolled device key; the session records the device.
    mode = device_policy.get_mode()
    device_ok, device_reason, device_did = device_policy.verify_device_proof(
        _bundle_cache, _session_store, body.device_proof, "login", None, mode,
        _ALLOWED_ORIGINS, _RP_ID,
    )
    if not device_ok:
        print(f"[device] login DENY did={body.did} reason={device_reason}", flush=True)
        raise HTTPException(status_code=_device_error_status(device_reason), detail=device_reason)

    refresh_token, refresh_exp = _session_store.issue_refresh_token(body.did, device_did=device_did)
    session_token, exp = _session_store.issue_session_token(
        body.did, refresh_token_hex=refresh_token, device_did=device_did
    )

    return {
        "session_token": session_token,
        "refresh_token": refresh_token,
        "did": body.did,
        "expires_at": exp,
        "refresh_expires_at": refresh_exp,
        "device_did": device_did,
    }


@app.get("/login/verify")
def login_verify(authorization: str | None = Header(default=None)):
    """Verify a session token."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    try:
        payload = _session_store.verify_session_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if _session_store.is_jti_revoked(payload["jti"]):
        raise HTTPException(status_code=401, detail="Session has been revoked")
    return {"did": payload["sub"], "expires_at": payload["exp"]}


@app.post("/login/refresh")
def login_refresh(body: LoginRefreshRequest):
    """Exchange refresh token for new session token."""
    entry = _session_store.consume_refresh_token(body.refresh_token)
    if entry is None:
        raise HTTPException(status_code=401, detail="Refresh token not found or expired")
    if int(time.time()) > entry["expires_at"]:
        _session_store.revoke_refresh_token(body.refresh_token)
        raise HTTPException(status_code=401, detail="Refresh token not found or expired")
    if not _bundle_cache.is_did_active(entry["did"]):
        raise HTTPException(status_code=401, detail="DID not active in trust bundle")

    # Device binding (feature 011): refresh must re-prove possession of the SAME
    # device the session was minted on; legacy device-less sessions fail closed
    # under binding modes (FR-015).
    mode = device_policy.get_mode()
    session_device = entry.get("device_did", "")
    if mode != device_policy.MODE_OFF:
        if not session_device:
            raise HTTPException(status_code=403, detail=device_policy.REASON_PROOF_REQUIRED)
        device_ok, device_reason, _ = device_policy.verify_device_proof(
            _bundle_cache, _session_store, body.device_proof, "refresh", session_device,
            mode, _ALLOWED_ORIGINS, _RP_ID,
        )
        if not device_ok:
            print(f"[device] refresh DENY did={entry['did']} reason={device_reason}", flush=True)
            raise HTTPException(status_code=_device_error_status(device_reason), detail=device_reason)

    session_token, exp = _session_store.issue_session_token(
        entry["did"], refresh_token_hex=body.refresh_token, device_did=session_device
    )
    return {"session_token": session_token, "did": entry["did"], "expires_at": exp}


@app.post("/login/logout")
def login_logout(body: LoginLogoutRequest):
    """Invalidate refresh token (idempotent)."""
    _session_store.revoke_refresh_token(body.refresh_token)
    return {"ok": True}


# ── Protected resource endpoint (Feature 006) ─────────────────────────────────

@app.get("/api/me")
def api_me(authorization: str | None = Header(default=None)):
    """Return identity info for the authenticated session."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    try:
        payload = _session_store.verify_session_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if _session_store.is_jti_revoked(payload["jti"]):
        raise HTTPException(status_code=401, detail="Session has been revoked")
    did = payload["sub"]

    # Display-only device block (feature 011), resolved fresh from the bundle.
    device_info = None
    session_device = payload.get("dev", "")
    if session_device:
        record = device_policy.get_device_record(_bundle_cache, session_device)
        device_info = {
            "device_did": session_device,
            "zone": record["zone"] if record else None,
            "hardware_bound": record["hardware_bound"] if record else None,
        }

    return {
        "did": did,
        "issued_at": payload["iat"],
        "expires_at": payload["exp"],
        "message": f"Hello, {did}",
        "device": device_info,
    }


# ── Privilege-gated action (Feature 011) ──────────────────────────────────────

class PrivilegedActionRequest(BaseModel):
    required_privilege: str
    device_proof: dict[str, Any] | None = None


@app.post("/api/privileged-action")
def api_privileged_action(body: PrivilegedActionRequest, authorization: str | None = Header(default=None)):
    """Perform a privilege-gated action: session + per-request device proof +
    device zone must grant the privilege (checks in contract order)."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    try:
        payload = _session_store.verify_session_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if _session_store.is_jti_revoked(payload["jti"]):
        raise HTTPException(status_code=401, detail="Session has been revoked")

    if body.required_privilege not in device_policy.all_known_privileges():
        raise HTTPException(status_code=400, detail=f"Unknown privilege: {body.required_privilege}")

    did = payload["sub"]
    session_device = payload.get("dev", "")
    mode = device_policy.get_mode()

    # Per-request device proof (FR-018): the proof must come from the session's device.
    if mode != device_policy.MODE_OFF:
        if not session_device:
            print(f"[device] action DENY did={did} reason={device_policy.REASON_PROOF_REQUIRED}", flush=True)
            raise HTTPException(status_code=403, detail=device_policy.REASON_PROOF_REQUIRED)
        device_ok, device_reason, _ = device_policy.verify_device_proof(
            _bundle_cache, _session_store, body.device_proof, "action", session_device,
            mode, _ALLOWED_ORIGINS, _RP_ID,
        )
        if not device_ok:
            print(f"[device] action DENY did={did} device={session_device} reason={device_reason}", flush=True)
            raise HTTPException(status_code=_device_error_status(device_reason), detail=device_reason)

    # Zone → privileges, fresh from bundle metadata + zones.json (FR-011).
    record = device_policy.get_device_record(_bundle_cache, session_device) if session_device else None
    zone = record["zone"] if record else None
    granted = device_policy.resolve_privileges(zone)
    allowed = body.required_privilege in granted

    print(
        f"[device] action {'ALLOW' if allowed else 'DENY'} did={did} device={session_device} "
        f"zone={zone} privilege={body.required_privilege}"
        + ("" if allowed else f" reason={device_policy.REASON_PRIVILEGE_DENIED}"),
        flush=True,
    )
    if not allowed:
        raise HTTPException(status_code=403, detail=device_policy.REASON_PRIVILEGE_DENIED)

    return {
        "ok": True,
        "did": did,
        "device_did": session_device,
        "zone": zone,
        "privilege": body.required_privilege,
    }


# ── Session management endpoints (Feature 007) ────────────────────────────────

class SessionListRequest(BaseModel):
    refresh_token: str


@app.post("/api/sessions")
def api_sessions(body: SessionListRequest, authorization: str | None = Header(default=None)):
    """List all active sessions for the authenticated DID."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    try:
        payload = _session_store.verify_session_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if _session_store.is_jti_revoked(payload["jti"]):
        raise HTTPException(status_code=401, detail="Session has been revoked")
    did = payload["sub"]
    sessions = _session_store.list_sessions(did)
    current_prefix = body.refresh_token[:16] if body.refresh_token else ""
    for s in sessions:
        s["is_current"] = s["session_id"] == current_prefix
    return {"sessions": sessions}


@app.delete("/api/sessions/{session_id}")
def api_revoke_session(session_id: str, authorization: str | None = Header(default=None)):
    """Revoke a specific session by ID."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    try:
        payload = _session_store.verify_session_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if _session_store.is_jti_revoked(payload["jti"]):
        raise HTTPException(status_code=401, detail="Session has been revoked")
    # Scoped to the caller's own DID — cross-user revocation goes through
    # validator-quorum revocation of the DID in the trust bundle instead.
    found, _ = _session_store.revoke_session(session_id, did=payload["sub"])
    if not found:
        raise HTTPException(status_code=404, detail="Session not found")
    # self_revoked: the jti of the caller's session was just blocklisted
    self_revoked = _session_store.is_jti_revoked(payload["jti"])
    return {"ok": True, "self_revoked": self_revoked}
