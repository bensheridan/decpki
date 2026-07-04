"""Tests for BundleCache quorum verification, key pinning, and expiry (fix #3)."""
import os
import sys
import time

import cbor2

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "src"))

from decpki.bundle import generate_bundle
from decpki.models import IdentityLog, IdentityRecord, ValidatorNode

from bundle_cache import BundleCache


DID = "did:local:payments-svc"


def _make_bundle_file(tmp_path, validators=None, threshold=2, grace_seconds=3600):
    log = IdentityLog.empty()
    log.add(IdentityRecord(
        did=DID,
        public_key=b"\xab" * 32,
        issued_at=1000,
        issued_by=["did:local:validator-0"],
    ))
    if validators is None:
        validators = [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]
    raw = generate_bundle(log, validators, threshold=threshold, grace_seconds=grace_seconds)
    path = tmp_path / "bundle.cbor"
    path.write_bytes(raw)
    return path, validators


def _cache(path, validators=None):
    trusted = [v.public_key for v in validators] if validators is not None else None
    cache = BundleCache(bundle_path=str(path), trusted_validator_pubkeys=trusted)
    cache._load()
    return cache


def test_valid_bundle_with_pinned_keys_accepted(tmp_path):
    path, validators = _make_bundle_file(tmp_path)
    cache = _cache(path, validators)
    assert cache.is_did_active(DID) is True
    assert cache.is_did_active("did:local:unknown") is False


def test_bundle_signed_by_untrusted_validators_rejected(tmp_path):
    # Attacker generates a self-consistent bundle with their own quorum
    path, _attacker_validators = _make_bundle_file(tmp_path)
    honest_validators = [ValidatorNode.generate(f"did:local:honest-{i}") for i in range(3)]
    cache = _cache(path, honest_validators)
    assert cache.is_did_active(DID) is False


def test_prototype_mode_trusts_embedded_keys(tmp_path):
    path, _ = _make_bundle_file(tmp_path)
    cache = _cache(path, validators=None)
    assert cache.is_did_active(DID) is True


def test_tampered_bundle_rejected(tmp_path):
    path, validators = _make_bundle_file(tmp_path)
    # Extend expiry after signing — signature no longer covers the content
    m = cbor2.loads(path.read_bytes())
    m["expires_at"] += 86400
    path.write_bytes(cbor2.dumps(m, canonical=True))
    cache = _cache(path, validators)
    assert cache.is_did_active(DID) is False


def test_insufficient_quorum_rejected(tmp_path):
    path, validators = _make_bundle_file(tmp_path, threshold=2)
    m = cbor2.loads(path.read_bytes())
    m["signatures"] = m["signatures"][:1]  # strip to one signature
    path.write_bytes(cbor2.dumps(m, canonical=True))
    cache = _cache(path, validators)
    assert cache.is_did_active(DID) is False


def test_duplicate_signatures_count_once(tmp_path):
    path, validators = _make_bundle_file(tmp_path, threshold=2)
    m = cbor2.loads(path.read_bytes())
    m["signatures"] = [m["signatures"][0], m["signatures"][0]]  # same validator twice
    path.write_bytes(cbor2.dumps(m, canonical=True))
    cache = _cache(path, validators)
    assert cache.is_did_active(DID) is False


def test_expired_bundle_fails_closed(tmp_path):
    path, validators = _make_bundle_file(tmp_path, grace_seconds=-10)
    cache = _cache(path, validators)
    # Bundle is authentic but expired — revocation lag exceeded
    assert cache.is_did_active(DID) is False


def test_rejected_reload_keeps_previous_bundle(tmp_path):
    path, validators = _make_bundle_file(tmp_path)
    cache = _cache(path, validators)
    assert cache.is_did_active(DID) is True

    # Overwrite with a tampered bundle and reload — old bundle must survive
    m = cbor2.loads(path.read_bytes())
    m["expires_at"] += 86400
    path.write_bytes(cbor2.dumps(m, canonical=True))
    cache._load()
    assert cache.is_did_active(DID) is True


def test_trusted_keys_parsed_from_env(tmp_path, monkeypatch):
    path, validators = _make_bundle_file(tmp_path)
    monkeypatch.setenv(
        "TRUSTED_VALIDATOR_KEYS",
        ",".join(v.public_key.hex() for v in validators),
    )
    cache = BundleCache(bundle_path=str(path))
    cache._load()
    assert cache.is_did_active(DID) is True
