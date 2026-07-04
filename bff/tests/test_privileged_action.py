"""Feature 011 US3: POST /api/privileged-action — mode matrix, zone privileges,
per-request device proof cross-check, zone reassignment (SC-006)."""
import sys
import os

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "src"))

os.environ.setdefault("SESSION_SECRET", "test-secret-at-least-32-bytes-ok!")

import device as device_policy

# Reuse the wired environment and helpers from the binding suite.
from test_device_binding import (  # noqa: F401 (env fixture import)
    DEVICE_A, DEVICE_B, DEVICE_HW, _build_bundle, _login, _sig_proof, _webauthn_proof, env,
)


def _action(client, session_token, privilege, proof=None):
    body = {"required_privilege": privilege}
    if proof is not None:
        body["device_proof"] = proof
    return client.post("/api/privileged-action", json=body,
                       headers={"Authorization": f"Bearer {session_token}"})


def _bound_login(client, keys, device_key, device_did):
    return _login(client, keys, _sig_proof(client, device_key, device_did, "login")).json()


def test_unknown_privilege_400(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    r = _action(client, login["session_token"], "Launch Missiles",
                _sig_proof(client, keys.dev_a, DEVICE_A, "action"))
    assert r.status_code == 400


def test_zone_grants_privilege_allow(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)  # HighSecurityZone
    r = _action(client, login["session_token"], "Override Door",
                _sig_proof(client, keys.dev_a, DEVICE_A, "action"))
    assert r.status_code == 200
    body = r.json()
    assert body["zone"] == "HighSecurityZone"
    assert body["device_did"] == DEVICE_A


def test_zone_without_privilege_denied(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_b, DEVICE_B)  # LowSecurityZone
    ok = _action(client, login["session_token"], "View Cardholder PII",
                 _sig_proof(client, keys.dev_b, DEVICE_B, "action"))
    assert ok.status_code == 200
    denied = _action(client, login["session_token"], "Override Door",
                     _sig_proof(client, keys.dev_b, DEVICE_B, "action"))
    assert denied.status_code == 403
    assert denied.json()["detail"] == device_policy.REASON_PRIVILEGE_DENIED


def test_valid_token_without_proof_denied(env, monkeypatch):
    """Spec US3 scenario 5: a copied session token alone cannot act."""
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    r = _action(client, login["session_token"], "Override Door")
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_PROOF_REQUIRED


def test_valid_token_with_foreign_device_proof_denied(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    r = _action(client, login["session_token"], "Override Door",
                _sig_proof(client, keys.dev_b, DEVICE_B, "action"))
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_DEVICE_MISMATCH


def test_action_proof_is_single_use(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    proof = _sig_proof(client, keys.dev_a, DEVICE_A, "action")
    assert _action(client, login["session_token"], "Override Door", proof).status_code == 200
    replay = _action(client, login["session_token"], "Override Door", proof)
    assert replay.status_code == 401
    assert replay.json()["detail"] == device_policy.REASON_CHALLENGE_USED


def test_hardware_mode_full_path(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "hardware")
    login = _login(client, keys, _webauthn_proof(client, keys.dev_hw, DEVICE_HW, "login")).json()
    r = _action(client, login["session_token"], "Override Door",
                _webauthn_proof(client, keys.dev_hw, DEVICE_HW, "action"))
    assert r.status_code == 200


def test_mode_off_session_has_no_privileges(env, monkeypatch):
    """Mode off: no device, no zone, privileged actions are denied."""
    client, main_mod, keys, cache, _ = env
    monkeypatch.delenv("DEVICE_BINDING_MODE", raising=False)
    login = _login(client, keys).json()
    r = _action(client, login["session_token"], "Override Door")
    assert r.status_code == 403
    assert r.json()["detail"] == device_policy.REASON_PRIVILEGE_DENIED


def test_api_me_reports_device_block(env, monkeypatch):
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    r = client.get("/api/me", headers={"Authorization": f"Bearer {login['session_token']}"})
    assert r.status_code == 200
    device = r.json()["device"]
    assert device == {"device_did": DEVICE_A, "zone": "HighSecurityZone", "hardware_bound": False}


def test_zone_reassignment_reflected_after_bundle_refresh(env, monkeypatch, tmp_path):
    """SC-006: republished zone changes privileges on the next request, no re-login."""
    client, main_mod, keys, cache, _ = env
    monkeypatch.setenv("DEVICE_BINDING_MODE", "required")
    login = _bound_login(client, keys, keys.dev_a, DEVICE_A)
    assert _action(client, login["session_token"], "Override Door",
                   _sig_proof(client, keys.dev_a, DEVICE_A, "action")).status_code == 200

    # Republish with device A moved to LowSecurityZone and hot-swap the cache
    from decpki.bundle import generate_bundle
    from decpki.models import IdentityLog, IdentityRecord, ValidatorNode
    from bundle_cache import BundleCache

    log = IdentityLog.empty()
    log.add(IdentityRecord(did="did:local:user-binding-test",
                           public_key=keys.user.public_key().public_bytes_raw(),
                           issued_at=1000, issued_by=["v"]))
    log.add(IdentityRecord(did=DEVICE_A, public_key=keys.dev_a.public_key().public_bytes_raw(),
                           issued_at=1001, issued_by=["v"],
                           metadata={"type": "device", "zone": "LowSecurityZone", "hardware_bound": "false"}))
    validators = [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]
    path = tmp_path / "reassigned.cbor"
    path.write_bytes(generate_bundle(log, validators, threshold=2, grace_seconds=3600))
    new_cache = BundleCache(bundle_path=str(path), trusted_validator_pubkeys=[v.public_key for v in validators])
    new_cache._load()
    main_mod._bundle_cache = new_cache

    denied = _action(client, login["session_token"], "Override Door",
                     _sig_proof(client, keys.dev_a, DEVICE_A, "action"))
    assert denied.status_code == 403
    assert denied.json()["detail"] == device_policy.REASON_PRIVILEGE_DENIED
