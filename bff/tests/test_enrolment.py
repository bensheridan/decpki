"""Integration tests for the FIDO2 enrolment BFF endpoints."""
import base64
import hashlib
import json
import struct
import tempfile
import time
from pathlib import Path

import cbor2
import pytest
from fastapi.testclient import TestClient

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


def _make_cose_ed25519_key(x: bytes = b"\xab" * 32) -> dict:
    return {1: 1, 3: -8, -1: 6, -2: x}


def _make_auth_data(
    cose_key: dict,
    credential_id: bytes = b"\x01" * 16,
    flags: int = 0x41,  # AT | UP
    rp_id: bytes = b"localhost",
) -> bytes:
    rp_id_hash = hashlib.sha256(rp_id).digest()
    sign_count = struct.pack(">I", 0)
    aaguid = b"\x00" * 16
    cred_id_len = struct.pack(">H", len(credential_id))
    cose_bytes = cbor2.dumps(cose_key)
    return rp_id_hash + bytes([flags]) + sign_count + aaguid + cred_id_len + credential_id + cose_bytes


def _make_attestation_b64(
    cose_key: dict,
    credential_id: bytes = b"\x01" * 16,
    flags: int = 0x41,
    rp_id: bytes = b"localhost",
) -> str:
    auth_data = _make_auth_data(cose_key, credential_id, flags=flags, rp_id=rp_id)
    att_obj = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
    return base64.urlsafe_b64encode(att_obj).rstrip(b"=").decode()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture
def client(tmp_path):
    os.environ["ENROLMENT_DIR"] = str(tmp_path / "enrolments")
    os.environ["ENROLMENT_TTL_SECONDS"] = "3600"

    import importlib
    import enrolment as enrolment_mod
    import main as main_mod

    enrolment_mod._DEFAULT_DIR = tmp_path / "enrolments"
    main_mod._store = None
    main_mod._challenges.clear()
    main_mod._nonces.clear()

    from enrolment import EnrolmentStore
    main_mod._store = EnrolmentStore(enrolment_dir=tmp_path / "enrolments", threshold=2)

    from fastapi.testclient import TestClient
    return TestClient(main_mod.app)


def _make_credential(
    client,
    pubkey: bytes = b"\xab" * 32,
    cred_id: bytes = b"\x01" * 16,
    origin: str = "http://localhost:3000",
    flags: int = 0x41,
    rp_id: bytes = b"localhost",
):
    start_resp = client.post("/enrolment/start")
    assert start_resp.status_code == 200
    start = start_resp.json()

    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": start["challenge"],
        "origin": origin,
    }).encode()
    client_data_b64 = _b64url(client_data)
    att_b64 = _make_attestation_b64(_make_cose_ed25519_key(pubkey), cred_id, flags=flags, rp_id=rp_id)

    return start["pending_did"], {
        "id": _b64url(cred_id),
        "rawId": _b64url(cred_id),
        "type": "public-key",
        "response": {
            "clientDataJSON": client_data_b64,
            "attestationObject": att_b64,
        },
    }


def test_start_returns_options(client):
    resp = client.post("/enrolment/start")
    assert resp.status_code == 200
    data = resp.json()
    assert data["request_type"] == "new"
    assert data["pending_did"].startswith("did:local:")
    assert "challenge" in data
    assert {"type": "public-key", "alg": -8} in data["pubKeyCredParams"]
    assert {"type": "public-key", "alg": -7} in data["pubKeyCredParams"]


def test_submit_new_registration(client):
    pending_did, credential = _make_credential(client)
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["did"] == pending_did
    assert data["status"] == "pending"
    assert data["signatures_collected"] == 0
    assert data["threshold"] == 2


def test_get_status(client):
    pending_did, credential = _make_credential(client)
    submit = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert submit.status_code == 201
    request_id = submit.json()["request_id"]

    resp = client.get(f"/enrolment/{request_id}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending"


def test_duplicate_credential_rejected(client):
    cred_id = b"\x42" * 16
    pending_did, credential = _make_credential(client, cred_id=cred_id)
    client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })

    # Second attempt with the same credential_id but fresh challenge
    pending_did2, credential2 = _make_credential(client, cred_id=cred_id)
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did2,
        "credential": credential2,
        "ownership_assertion": None,
    })
    assert resp.status_code == 409


def test_unsupported_algorithm_rejected(client):
    start_resp = client.post("/enrolment/start")
    start = start_resp.json()

    # alg -257 is not ed25519 (-8) or ES256 (-7) — should be rejected
    unknown_alg_key = {1: 3, 3: -257, -1: b"\x00" * 32}
    att_b64 = _make_attestation_b64(unknown_alg_key)
    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": start["challenge"],
        "origin": "http://localhost:3000",
    }).encode()

    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "credential": {
            "id": _b64url(b"\x99" * 16),
            "rawId": _b64url(b"\x99" * 16),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data),
                "attestationObject": att_b64,
            },
        },
        "ownership_assertion": None,
    })
    assert resp.status_code == 422
    assert "Unsupported COSE algorithm" in resp.json()["detail"]


def test_list_requests(client):
    _did, cred = _make_credential(client, cred_id=b"\xaa" * 16)
    client.post("/enrolment/submit", json={
        "pending_did": _did,
        "credential": cred,
        "ownership_assertion": None,
    })
    resp = client.get("/enrolment/")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


# ── WebAuthn hardening: origin, rpIdHash, flags ────────────────────────────────

def test_submit_wrong_origin_rejected(client):
    pending_did, credential = _make_credential(client, origin="https://evil.example")
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 422
    assert "origin" in resp.json()["detail"]


def test_submit_wrong_rp_id_hash_rejected(client):
    pending_did, credential = _make_credential(client, rp_id=b"evil.example")
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 422
    assert "rpIdHash" in resp.json()["detail"]


def test_submit_missing_up_flag_rejected(client):
    # AT set but UP not set
    pending_did, credential = _make_credential(client, flags=0x40)
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 422
    assert "UP flag" in resp.json()["detail"]


def test_synced_passkey_rejected_when_device_bound_required(client, monkeypatch):
    monkeypatch.setenv("REQUIRE_DEVICE_BOUND", "1")
    # AT | UP | BE | BS — a synced passkey
    pending_did, credential = _make_credential(client, flags=0x41 | 0x08 | 0x10)
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 422
    assert "device-bound" in resp.json()["detail"]


def test_synced_passkey_accepted_by_default(client, monkeypatch):
    monkeypatch.delenv("REQUIRE_DEVICE_BOUND", raising=False)
    pending_did, credential = _make_credential(client, flags=0x41 | 0x08 | 0x10)
    resp = client.post("/enrolment/submit", json={
        "pending_did": pending_did,
        "credential": credential,
        "ownership_assertion": None,
    })
    assert resp.status_code == 201


# ── add_credential flow: ownership proof verification ──────────────────────────

def _write_promoted_enrolment(tmp_dir: Path, did: str, public_key_hex: str, credential_id: str):
    import uuid
    promoted = tmp_dir / "promoted"
    promoted.mkdir(parents=True, exist_ok=True)
    record = {
        "id": str(uuid.uuid4()),
        "did": did,
        "public_key_hex": public_key_hex,
        "credential_id": credential_id,
        "status": "promoted",
        "algorithm": "ed25519",
    }
    (promoted / f"{record['id']}.json").write_text(json.dumps(record))


def _sign_ownership_assertion(owner_key, nonce_b64: str, origin="http://localhost:3000"):
    """Build a genuinely signed WebAuthn assertion over the ownership nonce."""
    auth_data = hashlib.sha256(b"localhost").digest() + bytes([0x01]) + b"\x00\x00\x00\x01"
    client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": nonce_b64,
        "origin": origin,
    }).encode()
    sig = owner_key.sign(auth_data + hashlib.sha256(client_data).digest())
    return {
        "id": "owner-cred",
        "rawId": "owner-cred",
        "type": "public-key",
        "response": {
            "authenticatorData": _b64url(auth_data),
            "clientDataJSON": _b64url(client_data),
            "signature": _b64url(sig),
        },
    }


def _start_add_credential(client, tmp_path, did="did:local:owner-test"):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    owner_key = Ed25519PrivateKey.generate()
    owner_pub_hex = owner_key.public_key().public_bytes_raw().hex()
    _write_promoted_enrolment(tmp_path / "enrolments", did, owner_pub_hex, "owner-cred")

    start = client.post(f"/enrolment/start?did={did}")
    assert start.status_code == 200
    start_data = start.json()
    assert start_data["request_type"] == "add_credential"
    assert start_data["ownership_allow_credentials"][0]["id"] == "owner-cred"

    # New credential being added (fresh key, fresh credential id)
    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": start_data["challenge"],
        "origin": "http://localhost:3000",
    }).encode()
    new_credential = {
        "id": _b64url(b"\x77" * 16),
        "rawId": _b64url(b"\x77" * 16),
        "type": "public-key",
        "response": {
            "clientDataJSON": _b64url(client_data),
            "attestationObject": _make_attestation_b64(
                _make_cose_ed25519_key(b"\xcd" * 32), b"\x77" * 16
            ),
        },
    }
    return owner_key, start_data, new_credential


def test_add_credential_with_valid_ownership_proof(client, tmp_path):
    owner_key, start_data, new_credential = _start_add_credential(client, tmp_path)
    assertion = _sign_ownership_assertion(owner_key, start_data["ownership_nonce"])
    resp = client.post("/enrolment/submit", json={
        "pending_did": start_data["pending_did"],
        "credential": new_credential,
        "ownership_assertion": assertion,
    })
    assert resp.status_code == 201
    assert resp.json()["did"] == start_data["pending_did"]


def test_add_credential_with_wrong_key_rejected(client, tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    _owner_key, start_data, new_credential = _start_add_credential(client, tmp_path)
    attacker_key = Ed25519PrivateKey.generate()
    assertion = _sign_ownership_assertion(attacker_key, start_data["ownership_nonce"])
    resp = client.post("/enrolment/submit", json={
        "pending_did": start_data["pending_did"],
        "credential": new_credential,
        "ownership_assertion": assertion,
    })
    assert resp.status_code == 422
    assert "Ownership proof" in resp.json()["detail"]


def test_add_credential_with_garbage_assertion_rejected(client, tmp_path):
    _owner_key, start_data, new_credential = _start_add_credential(client, tmp_path)
    resp = client.post("/enrolment/submit", json={
        "pending_did": start_data["pending_did"],
        "credential": new_credential,
        "ownership_assertion": {"response": {}},
    })
    assert resp.status_code == 422
    assert "Ownership proof" in resp.json()["detail"]
