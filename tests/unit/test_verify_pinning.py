"""Tests for validator key pinning in decpki.verify (CLI-side trust model)."""
import cbor2
import pytest

from decpki import IdentityLog, IdentityRecord, ValidatorNode, Outcome, verify
from decpki.bundle import generate_bundle


DID = "did:local:payments-svc"


@pytest.fixture
def validators():
    return [ValidatorNode.generate(f"did:local:validator-{i}") for i in range(3)]


@pytest.fixture
def bundle_path(tmp_path, validators):
    log = IdentityLog.empty()
    log.add(IdentityRecord(
        did=DID,
        public_key=b"\xab" * 32,
        issued_at=1000,
        issued_by=["did:local:validator-0"],
    ))
    raw = generate_bundle(log, validators, threshold=2, grace_seconds=3600)
    path = tmp_path / "bundle.cbor"
    path.write_bytes(raw)
    return path


def test_verify_with_pinned_keys_valid(bundle_path, validators):
    result = verify(bundle_path, DID, trusted_validator_pubkeys=[v.public_key for v in validators])
    assert result.outcome == Outcome.VALID


def test_verify_rejects_bundle_from_untrusted_validators(bundle_path):
    honest = [ValidatorNode.generate(f"did:local:honest-{i}") for i in range(3)]
    result = verify(bundle_path, DID, trusted_validator_pubkeys=[v.public_key for v in honest])
    assert result.outcome == Outcome.QUORUM_FAILURE


def test_verify_without_pinning_trusts_embedded_keys(bundle_path):
    result = verify(bundle_path, DID)
    assert result.outcome == Outcome.VALID


def test_verify_duplicate_signatures_count_once(bundle_path, validators):
    m = cbor2.loads(bundle_path.read_bytes())
    m["signatures"] = [m["signatures"][0], m["signatures"][0]]
    bundle_path.write_bytes(cbor2.dumps(m, canonical=True))
    result = verify(bundle_path, DID, trusted_validator_pubkeys=[v.public_key for v in validators])
    assert result.outcome == Outcome.QUORUM_FAILURE


def test_verify_partial_pinning_below_threshold(bundle_path, validators):
    # Pin only one of the three signing validators — 1 < threshold 2
    result = verify(bundle_path, DID, trusted_validator_pubkeys=[validators[0].public_key])
    assert result.outcome == Outcome.QUORUM_FAILURE


def test_verify_tampered_signature_from_pinned_key(bundle_path, validators):
    m = cbor2.loads(bundle_path.read_bytes())
    sig = bytearray(m["signatures"][0]["sig"])
    sig[0] ^= 0xFF
    m["signatures"][0]["sig"] = bytes(sig)
    bundle_path.write_bytes(cbor2.dumps(m, canonical=True))
    result = verify(bundle_path, DID, trusted_validator_pubkeys=[v.public_key for v in validators])
    assert result.outcome == Outcome.TAMPERED
