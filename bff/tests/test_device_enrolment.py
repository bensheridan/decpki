"""Feature 011 US1: device enrolment — software and hardware paths, BE rejection,
metadata round-trip into a real bundle."""
import base64
import hashlib
import json
import struct
import sys
import os

import cbor2
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "src"))

os.environ.setdefault("SESSION_SECRET", "test-secret-at-least-32-bytes-ok!")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _make_attestation_b64(pubkey: bytes = b"\xcd" * 32, cred_id: bytes = b"\x21" * 16, flags: int = 0x41) -> str:
    cose_key = {1: 1, 3: -8, -1: 6, -2: pubkey}
    rp_id_hash = hashlib.sha256(b"localhost").digest()
    auth_data = (
        rp_id_hash + bytes([flags]) + struct.pack(">I", 0) + b"\x00" * 16
        + struct.pack(">H", len(cred_id)) + cred_id + cbor2.dumps(cose_key)
    )
    return _b64url(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data}))


@pytest.fixture
def client(tmp_path):
    os.environ["ENROLMENT_DIR"] = str(tmp_path / "enrolments")
    import main as main_mod
    from enrolment import EnrolmentStore
    from fastapi.testclient import TestClient

    main_mod._store = EnrolmentStore(enrolment_dir=tmp_path / "enrolments", threshold=2)
    main_mod._challenges.clear()
    return TestClient(main_mod.app)


def _start_device(client):
    resp = client.post("/enrolment/start?kind=device")
    assert resp.status_code == 200
    data = resp.json()
    assert data["request_kind"] == "device"
    assert data["pending_did"].startswith("did:local:device-")
    assert data["authenticatorSelection"]["authenticatorAttachment"] == "platform"
    return data


def test_software_device_enrolment_records_not_hardware_bound(client):
    start = _start_device(client)
    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "public_key_hex": "ab" * 32,
        "algorithm": "ed25519",
        "zone_hint": "HighSecurityZone",
    })
    assert resp.status_code == 201
    body = resp.json()
    assert body["key_kind"] == "software"
    assert body["hardware_bound"] is False
    assert body["did"] == start["pending_did"]


def test_software_device_enrolment_es256(client):
    start = _start_device(client)
    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "public_key_hex": "04" + "ab" * 64,
        "algorithm": "es256",
    })
    assert resp.status_code == 201
    assert resp.json()["hardware_bound"] is False


def test_software_device_bad_key_rejected(client):
    start = _start_device(client)
    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "public_key_hex": "zz" * 32,
        "algorithm": "ed25519",
    })
    assert resp.status_code == 422


def test_hardware_device_enrolment_be0_is_hardware_bound(client):
    start = _start_device(client)
    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": start["challenge"],
        "origin": "http://localhost:3000",
    }).encode()
    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "credential": {
            "id": _b64url(b"\x21" * 16),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data),
                "attestationObject": _make_attestation_b64(flags=0x41),  # AT|UP, BE=0
            },
        },
    })
    assert resp.status_code == 201
    body = resp.json()
    assert body["key_kind"] == "webauthn"
    assert body["hardware_bound"] is True


def test_hardware_device_enrolment_be1_rejected(client):
    start = _start_device(client)
    client_data = json.dumps({
        "type": "webauthn.create",
        "challenge": start["challenge"],
        "origin": "http://localhost:3000",
    }).encode()
    resp = client.post("/enrolment/submit", json={
        "pending_did": start["pending_did"],
        "credential": {
            "id": _b64url(b"\x22" * 16),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data),
                "attestationObject": _make_attestation_b64(flags=0x41 | 0x08),  # BE=1: synced
            },
        },
    })
    assert resp.status_code == 422
    assert "synced credential" in resp.json()["detail"]


def test_device_metadata_round_trips_into_bundle(tmp_path):
    """Promoted device facts (type/zone/hardware_bound) survive bundle round-trip
    and are readable through BundleCache — the source of truth for the BFF."""
    from decpki.bundle import generate_bundle
    from decpki.models import IdentityLog, IdentityRecord, ValidatorNode
    from bundle_cache import BundleCache
    import device as device_policy

    log = IdentityLog.empty()
    log.add(IdentityRecord(
        did="did:local:device-test-1",
        public_key=b"\xab" * 32,
        issued_at=1000,
        issued_by=["did:local:validator-0"],
        metadata={"type": "device", "zone": "HighSecurityZone", "hardware_bound": "true"},
    ))
    validators = [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]
    raw = generate_bundle(log, validators, threshold=2, grace_seconds=3600)
    path = tmp_path / "bundle.cbor"
    path.write_bytes(raw)

    cache = BundleCache(bundle_path=str(path), trusted_validator_pubkeys=[v.public_key for v in validators])
    cache._load()
    record = device_policy.get_device_record(cache, "did:local:device-test-1")
    assert record is not None
    assert record["zone"] == "HighSecurityZone"
    assert record["hardware_bound"] is True
    assert record["algorithm"] == "ed25519"


def test_user_record_is_not_a_device(tmp_path):
    from decpki.bundle import generate_bundle
    from decpki.models import IdentityLog, IdentityRecord, ValidatorNode
    from bundle_cache import BundleCache
    import device as device_policy

    log = IdentityLog.empty()
    log.add(IdentityRecord(
        did="did:local:user-1", public_key=b"\xab" * 32, issued_at=1000, issued_by=["v"],
    ))
    validators = [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]
    path = tmp_path / "bundle.cbor"
    path.write_bytes(generate_bundle(log, validators, threshold=2, grace_seconds=3600))
    cache = BundleCache(bundle_path=str(path), trusted_validator_pubkeys=[v.public_key for v in validators])
    cache._load()
    assert device_policy.get_device_record(cache, "did:local:user-1") is None
