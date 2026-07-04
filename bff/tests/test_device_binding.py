"""Feature 011 US2/US4: device challenges, proof verification, device-bound
login/refresh (FR-014 matrix), revocation and bundle-expiry fail-closed."""
import base64
import hashlib
import json
import sys
import os
import time
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "src"))

os.environ.setdefault("SESSION_SECRET", "test-secret-at-least-32-bytes-ok!")

from decpki.bundle import generate_bundle
from decpki.models import IdentityLog, IdentityRecord, ValidatorNode

import device as device_policy
from bundle_cache import BundleCache
from session import SqliteSessionStore


USER_DID = "did:local:user-binding-test"
DEVICE_A = "did:local:device-aaa"
DEVICE_B = "did:local:device-bbb"
DEVICE_HW = "did:local:device-hw"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Keys:
    def __init__(self):
        self.user = Ed25519PrivateKey.generate()
        self.dev_a = Ed25519PrivateKey.generate()
        self.dev_b = Ed25519PrivateKey.generate()
        self.dev_hw = Ed25519PrivateKey.generate()

    @staticmethod
    def pub_hex(key) -> str:
        return key.public_key().public_bytes_raw().hex()


def _build_bundle(tmp_path, keys: Keys, grace_seconds=3600, include_device_a=True):
    log = IdentityLog.empty()
    log.add(IdentityRecord(did=USER_DID, public_key=keys.user.public_key().public_bytes_raw(),
                           issued_at=1000, issued_by=["v"]))
    if include_device_a:
        log.add(IdentityRecord(did=DEVICE_A, public_key=keys.dev_a.public_key().public_bytes_raw(),
                               issued_at=1001, issued_by=["v"],
                               metadata={"type": "device", "zone": "HighSecurityZone", "hardware_bound": "false"}))
    log.add(IdentityRecord(did=DEVICE_B, public_key=keys.dev_b.public_key().public_bytes_raw(),
                           issued_at=1002, issued_by=["v"],
                           metadata={"type": "device", "zone": "LowSecurityZone", "hardware_bound": "false"}))
    log.add(IdentityRecord(did=DEVICE_HW, public_key=keys.dev_hw.public_key().public_bytes_raw(),
                           issued_at=1003, issued_by=["v"],
                           metadata={"type": "device", "zone": "HighSecurityZone", "hardware_bound": "true"}))
    validators = [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]
    raw = generate_bundle(log, validators, threshold=2, grace_seconds=grace_seconds)
    path = tmp_path / "bundle.cbor"
    path.write_bytes(raw)
    cache = BundleCache(bundle_path=str(path), trusted_validator_pubkeys=[v.public_key for v in validators])
    cache._load()
    return cache, validators


@pytest.fixture
def env(tmp_path, monkeypatch):
    """TestClient wired to a real bundle (user + 3 devices) and a fresh store."""
    keys = Keys()
    cache, validators = _build_bundle(tmp_path, keys)

    promoted_dir = tmp_path / "enrolments" / "promoted"
    promoted_dir.mkdir(parents=True)
    record = {
        "id": str(uuid.uuid4()),
        "did": USER_DID,
        "public_key_hex": Keys.pub_hex(keys.user),
        "credential_id": "cred-user",
        "status": "promoted",
        "algorithm": "ed25519",
    }
    (promoted_dir / f"{record['id']}.json").write_text(json.dumps(record))
    monkeypatch.setenv("ENROLMENT_DIR", str(tmp_path / "enrolments"))
    monkeypatch.setenv("SESSION_SECRET", "test-secret-at-least-32-bytes-ok!")

    import main as main_mod
    from fastapi.testclient import TestClient

    store = SqliteSessionStore(path=":memory:")
    with TestClient(main_mod.app) as client:
        main_mod._session_store = store
        main_mod._bundle_cache = cache
        yield client, main_mod, keys, cache, tmp_path
        store.close()


def _sig_proof(client, key, device_did: str, purpose: str) -> dict:
    r = client.post("/device/challenge", json={"purpose": purpose, "device_did": device_did})
    assert r.status_code == 200
    challenge_hex = r.json()["challenge"]
    signature = key.sign(bytes.fromhex(challenge_hex))
    return {
        "device_did": device_did,
        "challenge": challenge_hex,
        "kind": "sig",
        "payload": {"signature": _b64url(signature)},
    }


def _webauthn_proof(client, key, device_did: str, purpose: str, flags: int = 0x05) -> dict:
    r = client.post("/device/challenge", json={"purpose": purpose, "device_did": device_did})
    challenge_hex = r.json()["challenge"]
    auth_data = hashlib.sha256(b"localhost").digest() + bytes([flags]) + b"\x00\x00\x00\x01"
    client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": _b64url(bytes.fromhex(challenge_hex)),
        "origin": "http://localhost:3000",
    }).encode()
    sig = key.sign(auth_data + hashlib.sha256(client_data).digest())
    return {
        "device_did": device_did,
        "challenge": challenge_hex,
        "kind": "webauthn",
        "payload": {
            "authenticatorData": _b64url(auth_data),
            "clientDataJSON": _b64url(client_data),
            "signature": _b64url(sig),
        },
    }


def _login(client, keys: Keys, device_proof=None):
    start = client.post("/login/start", json={"did": USER_DID})
    assert start.status_code == 200
    challenge_b64 = start.json()["challenge"]
    challenge_bytes = base64.urlsafe_b64decode(challenge_b64 + "==")
    auth_data = hashlib.sha256(b"localhost").digest() + bytes([0x01]) + b"\x00\x00\x00\x01"
    client_data = json.dumps({
        "type": "webauthn.get",
        "challenge": _b64url(challenge_bytes),
        "origin": "http://localhost:3000",
    }).encode()
    sig = keys.user.sign(auth_data + hashlib.sha256(client_data).digest())
    body = {
        "did": USER_DID,
        "assertion": {
            "response": {
                "authenticatorData": _b64url(auth_data),
                "clientDataJSON": _b64url(client_data),
                "signature": _b64url(sig),
            }
        },
    }
    if device_proof is not None:
        body["device_proof"] = device_proof
    return client.post("/login/complete", json=body)


# ── device challenge store units (T006) ────────────────────────────────────────

class TestDeviceChallenges:
    def setup_method(self):
        self.store = SqliteSessionStore(path=":memory:")

    def teardown_method(self):
        self.store.close()

    def test_single_use(self):
        ch = self.store.create_device_challenge("login")
        assert self.store.consume_device_challenge(ch, "login") is True
        assert self.store.consume_device_challenge(ch, "login") is False

    def test_purpose_mismatch_rejected(self):
        ch = self.store.create_device_challenge("refresh")
        assert self.store.consume_device_challenge(ch, "action") is False

    def test_bound_device_mismatch_rejected(self):
        ch = self.store.create_device_challenge("refresh", device_did=DEVICE_A)
        assert self.store.consume_device_challenge(ch, "refresh", device_did=DEVICE_B) is False

    def test_expired_rejected(self):
        ch = self.store.create_device_challenge("login")
        self.store._conn.execute(
            "UPDATE device_challenges SET expires_at = ? WHERE challenge_hex = ?",
            (int(time.time()) - 1, ch),
        )
        self.store._conn.commit()
        assert self.store.consume_device_challenge(ch, "login") is False

    def test_survives_restart(self, tmp_path):
        path = str(tmp_path / "bff.db")
        s1 = SqliteSessionStore(path=path)
        ch = s1.create_device_challenge("login")
        s1.close()
        s2 = SqliteSessionStore(path=path)
        assert s2.consume_device_challenge(ch, "login") is True
        s2.close()


# ── verify_device_proof units (T007) ───────────────────────────────────────────

class TestVerifyDeviceProof:
    def test_mode_off_always_passes(self, tmp_path):
        keys = Keys()
        cache, _ = _build_bundle(tmp_path, keys)
        store = SqliteSessionStore(path=":memory:")
        ok, reason, did = device_policy.verify_device_proof(
            cache, store, None, "login", None, device_policy.MODE_OFF,
            ["http://localhost:3000"], "localhost")
        assert ok is True
        store.close()

    def test_missing_proof_required(self, tmp_path):
        keys = Keys()
        cache, _ = _build_bundle(tmp_path, keys)
        store = SqliteSessionStore(path=":memory:")
        ok, reason, _ = device_policy.verify_device_proof(
            cache, store, None, "login", None, device_policy.MODE_REQUIRED,
            ["http://localhost:3000"], "localhost")
        assert (ok, reason) == (False, device_policy.REASON_PROOF_REQUIRED)
        store.close()

    def test_unknown_device(self, tmp_path):
        keys = Keys()
        cache, _ = _build_bundle(tmp_path, keys)
        store = SqliteSessionStore(path=":memory:")
        proof = {"device_did": "did:local:device-ghost", "challenge": "00", "kind": "sig", "payload": {}}
        ok, reason, _ = device_policy.verify_device_proof(
            cache, store, proof, "login", None, device_policy.MODE_REQUIRED,
            ["http://localhost:3000"], "localhost")
        assert (ok, reason) == (False, device_policy.REASON_UNKNOWN_DEVICE)
        store.close()

    def test_wrong_key_invalid_proof(self, tmp_path):
        keys = Keys()
        cache, _ = _build_bundle(tmp_path, keys)
        store = SqliteSessionStore(path=":memory:")
        ch = store.create_device_challenge("login", device_did=DEVICE_A)
        wrong = Ed25519PrivateKey.generate()
        proof = {"device_did": DEVICE_A, "challenge": ch, "kind": "sig",
                 "payload": {"signature": _b64url(wrong.sign(bytes.fromhex(ch)))}}
        ok, reason, _ = device_policy.verify_device_proof(
            cache, store, proof, "login", None, device_policy.MODE_REQUIRED,
            ["http://localhost:3000"], "localhost")
        assert (ok, reason) == (False, device_policy.REASON_INVALID_PROOF)
        store.close()

    def test_expired_bundle_fails_closed(self, tmp_path):
        keys = Keys()
        cache, _ = _build_bundle(tmp_path, keys, grace_seconds=-10)
        store = SqliteSessionStore(path=":memory:")
        ch = store.create_device_challenge("login", device_did=DEVICE_A)
        proof = {"device_did": DEVICE_A, "challenge": ch, "kind": "sig",
                 "payload": {"signature": _b64url(keys.dev_a.sign(bytes.fromhex(ch)))}}
        ok, reason, _ = device_policy.verify_device_proof(
            cache, store, proof, "login", None, device_policy.MODE_REQUIRED,
            ["http://localhost:3000"], "localhost")
        assert (ok, reason) == (False, device_policy.REASON_UNKNOWN_DEVICE)
        store.close()


# ── login/refresh integration: FR-014 matrix (T021) ────────────────────────────

def test_mode_off_login_without_proof_unchanged(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.delenv("DEVICE_BINDING_MODE", raising=False)
    r = _login(client, keys)
    assert r.status_code == 200
    assert r.json()["device_did"] == ""


def test_required_login_without_proof_rejected(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    r = _login(client, keys)
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_PROOF_REQUIRED


def test_required_login_with_valid_proof_binds_session(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    r = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login"))
    assert r.status_code == 200
    body = r.json()
    assert body["device_did"] == DEVICE_A
    from jose import jwt
    payload = jwt.decode(body["session_token"], os.environ["SESSION_SECRET"], algorithms=["HS256"])
    assert payload["dev"] == DEVICE_A


def test_refresh_from_same_device_succeeds(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()
    r = client.post("/login/refresh", json={
        "refresh_token": login["refresh_token"],
        "device_proof": _sig_proof(client, keys.dev_a, DEVICE_A, "refresh"),
    })
    assert r.status_code == 200


def test_refresh_from_other_device_rejected(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()
    r = client.post("/login/refresh", json={
        "refresh_token": login["refresh_token"],
        "device_proof": _sig_proof(client, keys.dev_b, DEVICE_B, "refresh"),
    })
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_DEVICE_MISMATCH


def test_refresh_without_proof_rejected(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()
    r = client.post("/login/refresh", json={"refresh_token": login["refresh_token"]})
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_PROOF_REQUIRED


def test_replayed_proof_rejected(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()
    proof = _sig_proof(client, keys.dev_a, DEVICE_A, "refresh")
    r1 = client.post("/login/refresh", json={"refresh_token": login["refresh_token"], "device_proof": proof})
    assert r1.status_code == 200
    r2 = client.post("/login/refresh", json={"refresh_token": login["refresh_token"], "device_proof": proof})
    assert r2.status_code == 401
    assert r2.json()["detail"] == device_policy.REASON_CHALLENGE_USED


def test_legacy_session_fails_closed_when_mode_enabled(env, monkeypatch):
    """FR-015: sessions created under mode off can't survive a stricter mode."""
    client, main_mod, keys, cache, _ = env
    monkeypatch.delenv("DEVICE_BINDING_MODE", raising=False)
    login = _login(client, keys).json()
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    r = client.post("/login/refresh", json={
        "refresh_token": login["refresh_token"],
        "device_proof": _sig_proof(client, keys.dev_a, DEVICE_A, "refresh"),
    })
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_PROOF_REQUIRED


def test_hardware_mode_rejects_software_device(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "hardware")
    r = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login"))
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_NOT_HARDWARE_BOUND


def test_hardware_mode_accepts_webauthn_device(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "hardware")
    r = _login(client, keys, _webauthn_proof(client, keys.dev_hw, DEVICE_HW, "login"))
    assert r.status_code == 200
    assert r.json()["device_did"] == DEVICE_HW


def test_session_listing_shows_device(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()
    r = client.post("/api/sessions", json={"refresh_token": login["refresh_token"]},
                    headers={"Authorization": f"Bearer {login['session_token']}"})
    assert r.status_code == 200
    sessions = r.json()["sessions"]
    assert any(s["device_did"] == DEVICE_A for s in sessions)


# ── US4: revocation & expiry fail closed (T030) ────────────────────────────────

def test_revoked_device_rejected_on_refresh_and_login(env, monkeypatch):
    client, main_mod, keys, cache, tmp_path = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login")).json()

    # "Revoke": republish the bundle without device A and hot-swap the cache
    new_cache, _ = _build_bundle(tmp_path, keys, include_device_a=False)
    main_mod._bundle_cache = new_cache

    r = client.post("/login/refresh", json={
        "refresh_token": login["refresh_token"],
        "device_proof": _sig_proof(client, keys.dev_a, DEVICE_A, "refresh"),
    })
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_UNKNOWN_DEVICE

    r2 = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login"))
    assert r2.status_code == 403
    assert r2.json()["detail"] == device_policy.REASON_UNKNOWN_DEVICE


def test_expired_bundle_rejects_device_ops(env, monkeypatch):
    client, main_mod, keys, cache, tmp_path = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    expired_cache, _ = _build_bundle(tmp_path, keys, grace_seconds=-10)
    main_mod._bundle_cache = expired_cache
    r = _login(client, keys, _sig_proof(client, keys.dev_a, DEVICE_A, "login"))
    # Fail closed: the user DID itself is also inactive under an expired bundle
    assert r.status_code in (401, 403)
