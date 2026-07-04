"""Device identity: bundle-backed device records, proof verification, zone policy.

Feature 011 — devices are ordinary bundle identities whose record metadata carries
{"type": "device", "zone": ..., "hardware_bound": ...}. This module is the only
device-trust seam: eligibility always resolves fresh from the BundleCache (which
fails closed on bundle expiry), and zone→privilege mapping reads zones.json fresh
per request. There is deliberately no local device registry.
"""
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ec import ECDSA, EllipticCurvePublicNumbers, SECP256R1
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from session import verify_assertion


MODE_OFF = "off"
MODE_REQUIRED = "required"
MODE_HARDWARE = "hardware"
_VALID_MODES = {MODE_OFF, MODE_REQUIRED, MODE_HARDWARE}

# Distinct rejection reasons (FR-014) — values double as client-facing error strings.
REASON_PROOF_REQUIRED = "device proof required"
REASON_UNKNOWN_DEVICE = "unknown or inactive device"
REASON_INVALID_PROOF = "invalid device proof"
REASON_CHALLENGE_USED = "challenge expired or already used"
REASON_NOT_HARDWARE_BOUND = "device not hardware-bound"
REASON_DEVICE_MISMATCH = "device does not match session"
REASON_PRIVILEGE_DENIED = "privilege denied"

_ZONES_PATH = Path(__file__).parent / "zones.json"


def get_mode() -> str:
    """Binding mode, read per request so tests/demos can switch without restart."""
    mode = os.environ.get("DEVICE_BINDING_MODE", MODE_OFF).strip().lower()
    return mode if mode in _VALID_MODES else MODE_OFF


def _is_true(value) -> bool:
    # Bundle metadata written via CLI --meta arrives as strings; accept both.
    return value is True or (isinstance(value, str) and value.lower() == "true")


def get_device_record(bundle_cache, device_did: str) -> dict | None:
    """Return {did, public_key_hex, algorithm, zone, hardware_bound} for an active
    device DID in the current (unexpired) bundle, else None. Fail closed: expired
    bundle or non-device record both yield None."""
    if not device_did:
        return None
    record = bundle_cache.get_did(device_did)
    if record is None:
        return None
    meta = getattr(record, "metadata", {}) or {}
    if meta.get("type") != "device":
        return None
    pubkey = bytes(record.public_key)
    # Key length identifies the algorithm: 32-byte raw = ed25519, 65-byte
    # uncompressed point = es256 (mirrors the WebAuthn dual-algorithm support).
    algorithm = "ed25519" if len(pubkey) == 32 else "es256"
    return {
        "did": device_did,
        "public_key_hex": pubkey.hex(),
        "algorithm": algorithm,
        "zone": meta.get("zone", ""),
        "hardware_bound": _is_true(meta.get("hardware_bound")),
    }


def _b64url_decode(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/")
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.b64decode(s)


def _verify_sig_proof(payload: dict, public_key_hex: str, algorithm: str, challenge_hex: str) -> bool:
    """kind="sig": signature over the raw challenge bytes by the enrolled key.
    WebCrypto ECDSA emits raw r||s (64 bytes); convert to DER for verification."""
    try:
        sig = _b64url_decode(payload.get("signature", ""))
        data = bytes.fromhex(challenge_hex)
        if algorithm == "es256":
            pub_bytes = bytes.fromhex(public_key_hex)
            x = int.from_bytes(pub_bytes[1:33], "big")
            y = int.from_bytes(pub_bytes[33:65], "big")
            pub = EllipticCurvePublicNumbers(x=x, y=y, curve=SECP256R1()).public_key()
            if len(sig) == 64:
                sig = encode_dss_signature(
                    int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
                )
            pub.verify(sig, data, ECDSA(hashes.SHA256()))
        else:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(sig, data)
        return True
    except Exception:
        return False


def verify_device_proof(
    bundle_cache,
    session_store,
    proof: dict | None,
    purpose: str,
    expected_device_did: str | None,
    mode: str,
    allowed_origins: list[str],
    rp_id: str,
) -> tuple[bool, str, str]:
    """Verify a device proof for the given purpose under the given mode.

    Returns (ok, reason, device_did). reason is one of the REASON_* constants
    (FR-014 distinct outcomes); device_did is set on success.
    """
    if mode == MODE_OFF:
        return True, "", ""

    if not proof or not isinstance(proof, dict):
        return False, REASON_PROOF_REQUIRED, ""

    device_did = proof.get("device_did", "")
    challenge_hex = proof.get("challenge", "")
    kind = proof.get("kind", "")
    payload = proof.get("payload") or {}

    if expected_device_did is not None and device_did != expected_device_did:
        return False, REASON_DEVICE_MISMATCH, device_did

    record = get_device_record(bundle_cache, device_did)
    if record is None:
        return False, REASON_UNKNOWN_DEVICE, device_did

    if mode == MODE_HARDWARE and (not record["hardware_bound"] or kind != "webauthn"):
        return False, REASON_NOT_HARDWARE_BOUND, device_did

    if not session_store.consume_device_challenge(challenge_hex, purpose, device_did):
        return False, REASON_CHALLENGE_USED, device_did

    if kind == "webauthn":
        ok = verify_assertion(
            authenticator_data_b64=payload.get("authenticatorData", ""),
            client_data_json_b64=payload.get("clientDataJSON", ""),
            signature_b64=payload.get("signature", ""),
            public_key_hex=record["public_key_hex"],
            expected_challenge_hex=challenge_hex,
            algorithm=record["algorithm"],
            expected_origins=allowed_origins,
            expected_rp_id=rp_id,
            require_uv=True,
        )
    elif kind == "sig":
        ok = _verify_sig_proof(payload, record["public_key_hex"], record["algorithm"], challenge_hex)
    else:
        ok = False

    if not ok:
        return False, REASON_INVALID_PROOF, device_did
    return True, "", device_did


# ── zone → privilege policy (deployment config, read fresh per request) ────────

def resolve_privileges(zone: str | None) -> list[str]:
    if not zone:
        return []
    zones = _read_zones()
    return list(zones.get(zone, []))


def all_known_privileges() -> set[str]:
    zones = _read_zones()
    return {p for privileges in zones.values() for p in privileges}


def _read_zones() -> dict:
    try:
        return json.loads(_ZONES_PATH.read_text())
    except Exception:
        return {}
