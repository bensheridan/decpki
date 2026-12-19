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


def _forged_bundle(tmp_path, threshold=0):
    """A bundle made with no validator key: no signatures, and a threshold of its choosing."""
    import time

    from decpki.bundle import serialise_record
    from decpki.merkle import _leaf_hash, build_tree, get_proof, get_root

    rec = IdentityRecord(did="did:evil", public_key=b"\x11" * 32, issued_at=1, issued_by=[])
    leaf = serialise_record(rec)
    tree = build_tree([leaf])
    identity = {
        "did": rec.did, "issued_at": 1, "issued_by": [], "meta": {}, "pubkey": rec.public_key,
        "revoked_at": None, "valid_until": None,
        "proof": {"leaf": _leaf_hash(leaf), "root": get_root(tree), "siblings": get_proof(tree, 0)},
    }
    raw = cbor2.dumps({
        "expires_at": int(time.time()) + 3600, "fmt_ver": 1, "identities": [identity],
        "issued_at": 0, "signatures": [], "snap_block": 1, "snap_root": get_root(tree),
        "threshold": threshold, "val_set": [],
    }, canonical=True)
    path = tmp_path / "forged.cbor"
    path.write_bytes(raw)
    return path


@pytest.mark.parametrize("threshold", [0, -1])
def test_forged_zero_threshold_bundle_rejected_with_pinned_keys(tmp_path, validators, threshold):
    path = _forged_bundle(tmp_path, threshold)
    result = verify(path, "did:evil", trusted_validator_pubkeys=[v.public_key for v in validators])
    assert result.outcome == Outcome.QUORUM_FAILURE


def test_forged_zero_threshold_bundle_rejected_without_pinning(tmp_path):
    result = verify(_forged_bundle(tmp_path), "did:evil")
    assert result.outcome == Outcome.QUORUM_FAILURE


def test_min_quorum_raises_bundle_threshold(bundle_path, validators):
    # The bundle says 2-of-3 and carries 3 signatures; a client that demands 4 refuses it.
    pins = [v.public_key for v in validators]
    assert verify(bundle_path, DID, trusted_validator_pubkeys=pins, min_quorum=3).outcome == Outcome.VALID
    assert verify(bundle_path, DID, trusted_validator_pubkeys=pins, min_quorum=4).outcome == Outcome.QUORUM_FAILURE


def test_min_quorum_zero_is_the_old_behaviour(tmp_path, validators):
    path = _forged_bundle(tmp_path)
    pins = [v.public_key for v in validators]
    assert verify(path, "did:evil", trusted_validator_pubkeys=pins, min_quorum=0).outcome == Outcome.VALID


def test_integrity_check_rejects_forged_bundle(tmp_path, validators):
    # The BFF's bundle cache goes through verify_bundle_integrity.
    from decpki.bundle import deserialise_bundle
    from decpki.verify import verify_bundle_integrity

    bundle = deserialise_bundle(_forged_bundle(tmp_path).read_bytes())
    ok, msg = verify_bundle_integrity(bundle, [v.public_key for v in validators])
    assert not ok and "quorum failure" in msg


def test_cli_min_quorum(tmp_path, validators):
    from click.testing import CliRunner

    from cli.decpki_cli import cli

    path = _forged_bundle(tmp_path)
    key = validators[0].public_key.hex()
    args = ["verify", "--bundle", str(path), "--did", "did:evil", "--trusted-key", key]
    assert CliRunner().invoke(cli, args).exit_code == 8
    assert CliRunner().invoke(cli, args + ["--min-quorum", "0"]).exit_code == 0
