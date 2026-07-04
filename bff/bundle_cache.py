"""BFF-side trust bundle loader with background refresh and quorum verification.

Environment variables
---------------------
BUNDLE_PATH             : path to the trust bundle CBOR file
BUNDLE_REFRESH_INTERVAL : reload interval in seconds (default 300)
TRUSTED_VALIDATOR_KEYS  : comma-separated hex Ed25519 validator public keys.
                          When set, only bundle signatures from these pinned
                          keys count toward the quorum threshold. When unset,
                          the keys embedded in the bundle are trusted
                          (prototype mode — a self-consistent forged bundle
                          would be accepted).
"""
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from decpki.bundle import deserialise_bundle
from decpki.verify import verify_bundle_integrity


class BundleCache:
    def __init__(
        self,
        bundle_path: str | None = None,
        refresh_interval_seconds: int | None = None,
        trusted_validator_pubkeys: list[bytes] | None = None,
    ):
        self._path = bundle_path or os.environ.get("BUNDLE_PATH", "/tmp/bundle.cbor")
        self._interval = refresh_interval_seconds or int(
            os.environ.get("BUNDLE_REFRESH_INTERVAL", "300")
        )
        self._bundle = None
        self._lock = threading.Lock()

        if trusted_validator_pubkeys is not None:
            self._trusted_keys = trusted_validator_pubkeys
        else:
            env = os.environ.get("TRUSTED_VALIDATOR_KEYS", "")
            keys = [bytes.fromhex(k.strip()) for k in env.split(",") if k.strip()]
            self._trusted_keys = keys or None
        if self._trusted_keys is None:
            print(
                "[bundle_cache] WARNING: TRUSTED_VALIDATOR_KEYS not set — trusting "
                "validator keys embedded in the bundle (prototype mode)",
                flush=True,
            )

    def _load(self):
        try:
            data = Path(self._path).read_bytes()
            bundle = deserialise_bundle(data)
        except Exception as exc:
            print(f"[bundle_cache] failed to load {self._path}: {exc}", flush=True)
            return

        ok, msg = verify_bundle_integrity(bundle, self._trusted_keys)
        if not ok:
            # Keep serving the previously verified bundle rather than a bad one.
            print(f"[bundle_cache] REJECTED bundle {self._path}: {msg}", flush=True)
            return

        with self._lock:
            self._bundle = bundle

    def start(self):
        self._load()

        def _loop():
            while True:
                time.sleep(self._interval)
                self._load()

        t = threading.Thread(target=_loop, daemon=True, name="bundle-cache-refresh")
        t.start()

    def get_did(self, did: str):
        now = time.time()
        with self._lock:
            if self._bundle is None:
                return None
            if self._bundle.expires_at <= now:
                # Expired bundle = revocation lag exceeded; fail closed.
                return None
            for entry in self._bundle.identities:
                record = entry.record
                if (
                    record.did == did
                    and record.revoked_at is None
                    and (record.valid_until is None or record.valid_until > now)
                ):
                    return record
        return None

    def is_did_active(self, did: str) -> bool:
        return self.get_did(did) is not None
