import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

from .bundle import deserialise_bundle, serialise_bundle_for_signing, serialise_record
from .exceptions import BundleDecodeError
from .merkle import verify_proof, _leaf_hash
from .models import TrustBundle


# A bundle states its own threshold, but nothing authenticates that number until enough
# signatures check out: a forged bundle can say "threshold: 0" and carry no signatures.
# So the client also holds a floor, and the quorum needed is the larger of the two.
DEFAULT_MIN_QUORUM = 1


def required_quorum(bundle_threshold: int, min_quorum: int) -> int:
    """The number of distinct trusted signers a bundle needs."""
    return max(bundle_threshold, min_quorum)


class Outcome(str, Enum):
    VALID = "valid"
    NOT_FOUND = "not_found"
    EXPIRED = "expired"
    TAMPERED = "tampered"
    INVALID = "invalid"
    QUORUM_FAILURE = "quorum_failure"


@dataclass
class VerifyResult:
    outcome: Outcome
    did: str
    bundle_expires_at: int
    record: object | None
    message: str


def verify_bundle_integrity(
    bundle: TrustBundle,
    trusted_validator_pubkeys: list[bytes] | None = None,
    min_quorum: int = DEFAULT_MIN_QUORUM,
) -> tuple[bool, str]:
    """Verify a bundle's validator quorum signatures and Merkle root.

    When trusted_validator_pubkeys is given, only signatures from those pinned
    keys count toward the threshold; otherwise the keys embedded in the bundle
    are trusted (prototype mode — a forged bundle passes if self-consistent).
    Duplicate signatures from the same validator count once. The quorum is the
    bundle's threshold or min_quorum, whichever is larger. Expiry is NOT
    checked here — callers must check bundle.expires_at at time of use.

    Returns (ok, message).
    """
    from .bundle import serialise_bundle_for_signing as _sfs
    from .merkle import build_tree, get_root

    signing_bundle = TrustBundle(
        format_version=bundle.format_version,
        snapshot_block=bundle.snapshot_block,
        snapshot_root=bundle.snapshot_root,
        issued_at=bundle.issued_at,
        expires_at=bundle.expires_at,
        threshold=bundle.threshold,
        validator_set=bundle.validator_set,
        identities=bundle.identities,
        signatures=[],
    )
    signing_bytes = _sfs(signing_bundle)

    valid_signers: set[bytes] = set()
    for sig in bundle.signatures:
        if (
            trusted_validator_pubkeys is not None
            and sig.validator_pubkey not in trusted_validator_pubkeys
        ):
            continue  # signatures from unpinned keys don't count
        try:
            pub = Ed25519PublicKey.from_public_bytes(sig.validator_pubkey)
            pub.verify(sig.signature, signing_bytes)
        except Exception:
            return False, f"signature verification failed for {sig.validator_did}"
        valid_signers.add(sig.validator_pubkey)

    needed = required_quorum(bundle.threshold, min_quorum)
    if len(valid_signers) < needed:
        return False, (
            f"quorum failure: {len(valid_signers)} valid signature(s) from distinct"
            f" trusted validators, {needed} required"
        )

    active_sorted = sorted(bundle.identities, key=lambda e: e.record.did)
    leaf_data = [serialise_record(e.record) for e in active_sorted]
    if get_root(build_tree(leaf_data)) != bundle.snapshot_root:
        return False, "Merkle root mismatch — bundle contents were altered"

    return True, "ok"


def verify(
    bundle_path: str | Path,
    did: str,
    trusted_validator_pubkeys: list[bytes] | None = None,
    min_quorum: int = DEFAULT_MIN_QUORUM,
) -> VerifyResult:
    raw = Path(bundle_path).read_bytes()
    bundle = deserialise_bundle(raw)

    def result(outcome: Outcome, record=None, msg: str = "") -> VerifyResult:
        return VerifyResult(
            outcome=outcome,
            did=did,
            bundle_expires_at=bundle.expires_at,
            record=record,
            message=msg,
        )

    # 1. Signature verification — reconstruct signing bytes (signatures=[]).
    # When trusted_validator_pubkeys is given, only signatures from those pinned
    # keys count toward the quorum; otherwise the keys embedded in the bundle
    # are trusted. Duplicate signatures from the same validator count once.
    signing_bundle = TrustBundle(
        format_version=bundle.format_version,
        snapshot_block=bundle.snapshot_block,
        snapshot_root=bundle.snapshot_root,
        issued_at=bundle.issued_at,
        expires_at=bundle.expires_at,
        threshold=bundle.threshold,
        validator_set=bundle.validator_set,
        identities=bundle.identities,
        signatures=[],
    )
    signing_bytes = serialise_bundle_for_signing(signing_bundle)

    valid_signers: set[bytes] = set()
    for sig in bundle.signatures:
        if (
            trusted_validator_pubkeys is not None
            and sig.validator_pubkey not in trusted_validator_pubkeys
        ):
            continue
        try:
            pub = Ed25519PublicKey.from_public_bytes(sig.validator_pubkey)
            pub.verify(sig.signature, signing_bytes)
        except (InvalidSignature, Exception):
            return result(
                Outcome.TAMPERED,
                msg=f"TAMPERED: signature verification failed for {sig.validator_did}",
            )
        valid_signers.add(sig.validator_pubkey)

    # 2. Quorum check — distinct trusted validators only, and never fewer than
    # the client's own floor.
    needed = required_quorum(bundle.threshold, min_quorum)
    if len(valid_signers) < needed:
        return result(
            Outcome.QUORUM_FAILURE,
            msg=(
                f"QUORUM FAILURE: bundle has {len(valid_signers)} valid signature(s)"
                f" from distinct trusted validators, {needed} required"
            ),
        )

    # 3. Expiry check
    if bundle.expires_at <= time.time():
        import datetime
        expired_at = datetime.datetime.fromtimestamp(bundle.expires_at, tz=datetime.timezone.utc)
        return result(
            Outcome.EXPIRED,
            msg=f"EXPIRED: bundle expired at {expired_at.isoformat()}",
        )

    # 4. Merkle root recomputation
    from .bundle import serialise_record
    from .merkle import build_tree, get_root
    active_sorted = sorted(bundle.identities, key=lambda e: e.record.did)
    leaf_data = [serialise_record(e.record) for e in active_sorted]
    tree = build_tree(leaf_data)
    computed_root = get_root(tree)
    if computed_root != bundle.snapshot_root:
        return result(
            Outcome.INVALID,
            msg=f"INVALID: Merkle root mismatch — bundle may be corrupted",
        )

    # 5. DID lookup
    entry = next((e for e in bundle.identities if e.record.did == did), None)
    if entry is None:
        return result(
            Outcome.NOT_FOUND,
            msg=f"NOT FOUND: {did} is not in this bundle",
        )

    # 6. Inclusion proof
    leaf_bytes = serialise_record(entry.record)
    if not verify_proof(leaf_bytes, entry.proof.siblings, bundle.snapshot_root):
        return result(
            Outcome.INVALID,
            record=entry.record,
            msg=f"INVALID: Merkle proof verification failed for {did}",
        )

    return result(
        Outcome.VALID,
        record=entry.record,
        msg=f"VALID: {did} is a trusted identity",
    )
