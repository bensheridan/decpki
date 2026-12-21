#!/usr/bin/env python3
"""Writes test vectors for the Rust mirror of the Rattle code (tools/to_rust.py), from independent
implementations: hashlib, `cryptography` (OpenSSL), cbor2, and decpki's own Python.

Usage: python3 tests/gen_vectors.py PATH_TO_DECPKI_SRC OUT_FILE

Each line is a kind, then fields in hex, separated by spaces. `-` is an empty field.
"""
import hashlib
import os
import random
import sys
import tempfile
import time

import cbor2
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

sys.path.insert(0, sys.argv[1])
from decpki import verify as py_verify  # noqa: E402
from decpki.bundle import generate_bundle, serialise_record  # noqa: E402
from decpki.exceptions import BundleDecodeError  # noqa: E402
from decpki.merkle import _leaf_hash, build_tree, get_proof, get_root  # noqa: E402
from decpki.models import IdentityLog, IdentityRecord, ValidatorNode  # noqa: E402
from decpki.quorum import register_identity  # noqa: E402

import inspect  # noqa: E402

if "min_quorum" not in inspect.signature(py_verify).parameters:
    sys.exit("decpki's verify has no min_quorum: use a checkout with the quorum floor fix (PR #1, 6e0d022)")

rng = random.Random(int(os.environ.get("SEED", "1")))
lines = []


def h(b):
    return b.hex() if b else "-"


def emit(*fields):
    lines.append(" ".join(fields))


# --- SHA-2: lengths around every padding edge.
for n in list(range(0, 260)) + [1000, 4096, 10007]:
    m = rng.randbytes(n)
    emit("sha256", h(m), hashlib.sha256(m).hexdigest())
    emit("sha512", h(m), hashlib.sha512(m).hexdigest())

# --- Ed25519.
L = 2 ** 252 + 27742317777372353535851937790883648493
P = 2 ** 255 - 19


def ossl(pk, msg, sig):
    try:
        Ed25519PublicKey.from_public_bytes(pk).verify(sig, msg)
        return "1"
    except Exception:
        return "0"


for i in range(150):
    sk = Ed25519PrivateKey.generate()
    pk = sk.public_key().public_bytes_raw()
    msg = rng.randbytes(rng.choice([0, 1, 31, 32, 64, 200, 1000]))
    sig = sk.sign(msg)
    cases = [(pk, msg, sig)]
    bad = bytearray(sig); bad[rng.randrange(64)] ^= 1 << rng.randrange(8); cases.append((pk, msg, bytes(bad)))
    badm = bytearray(msg or b"\x00"); badm[0] ^= 1; cases.append((pk, bytes(badm), sig))
    badk = bytearray(pk); badk[rng.randrange(32)] ^= 1 << rng.randrange(8); cases.append((bytes(badk), msg, sig))
    s = int.from_bytes(sig[32:], "little")
    cases.append((pk, msg, sig[:32] + (s + L).to_bytes(32, "little")))      # S + L: same point, S ≥ L
    cases.append((pk, msg, sig[:63]))                                         # short
    cases.append((pk[:31], msg, sig))
    for c in cases:
        emit("ed25519", h(c[0]), h(c[1]), h(c[2]), ossl(*c))

# Keys with a small-order part, A = [a]B + T where T has order 8. [k]A depends on k mod 8L, so
# these catch a k that isn't reduced mod L. The arithmetic below is only to build the inputs;
# OpenSSL decides which signatures are valid.
def inv(x): return pow(x, P - 2, P)
D_ = -121665 * inv(121666) % P
def add(p, q):
    (x1, y1), (x2, y2) = p, q
    t = D_ * x1 * x2 * y1 * y2
    return ((x1 * y2 + y1 * x2) * inv(1 + t) % P, (y1 * y2 + x1 * x2) * inv(1 - t) % P)
def mul(n, p):
    acc = (0, 1)
    for bit in bin(n)[2:]:
        acc = add(acc, acc)
        if bit == "1":
            acc = add(acc, p)
    return acc
def enc(p): return (p[1] | ((p[0] & 1) << 255)).to_bytes(32, "little")
By = 4 * inv(5) % P
def recover_x(y, sign):
    u, v = (y * y - 1) % P, (D_ * y * y + 1) % P
    x = pow(u * inv(v), (P + 3) // 8, P)
    if (v * x * x - u) % P:
        x = x * pow(2, (P - 1) // 4, P) % P
    return P - x if (x & 1) != sign else x
Bp = (recover_x(By, 0), By)
# A point of order 8: one with x² = u/v solvable and [4]T = (0, -1).
T8 = None
for y in range(2, 10000):
    u, v = (y * y - 1) % P, (D_ * y * y + 1) % P
    x2 = u * inv(v) % P
    if pow(x2, (P - 1) // 2, P) != 1:
        continue
    q = mul(L, (recover_x(y, 0), y))
    if q != (0, 1) and mul(4, q) != (0, 1):
        T8 = q
        break
assert mul(8, T8) == (0, 1)
for i in range(40):
    a = rng.randrange(1, L)
    A = enc(add(mul(a, Bp), T8))
    r = rng.randrange(1, L)
    R = enc(mul(r, Bp))
    for tries in range(64):
        msg = rng.randbytes(16)
        k = int.from_bytes(hashlib.sha512(R + A + msg).digest(), "little") % L
        if i % 2 == 0 or k % 8 == 0:   # half of them chosen so that OpenSSL accepts
            break
    sig = R + ((r + k * a) % L).to_bytes(32, "little")
    emit("ed25519", h(A), h(msg), h(sig), ossl(A, msg, sig))

# Keys whose y is not below p: RFC 8032 rejects them, OpenSSL may not. Recorded, not compared.
for y in [P, P + 1, 2 ** 255 - 1]:
    emit("ed25519_noncanonical_key", h(y.to_bytes(32, "little")))

# --- CBOR: canonical encodings must decode and re-encode to themselves.
def value(depth):
    k = rng.randrange(9 if depth < 4 else 6)
    if k == 0: return rng.choice([0, 1, 23, 24, 255, 256, 65535, 65536, 2**32 - 1, 2**32, 2**64 - 1, rng.randrange(2**64)])
    if k == 1: return -1 - rng.choice([0, 23, 24, 255, 256, 2**32, 2**64 - 1])
    if k == 2: return rng.randbytes(rng.choice([0, 1, 23, 24, 300]))
    if k == 3: return "".join(rng.choice(["a", "é", "€", "𝄞", "z"]) for _ in range(rng.randrange(30)))
    if k == 4: return rng.choice([None, True, False])
    if k == 5: return rng.choice(["x", ""])
    if k in (6, 7): return [value(depth + 1) for _ in range(rng.randrange(5))]
    return {"".join(rng.choice("abcdefgh") for _ in range(rng.randrange(1, 6))): value(depth + 1) for _ in range(rng.randrange(6))}


for i in range(400):
    emit("cbor_ok", h(cbor2.dumps(value(0), canonical=True)))
deep = 0
for _ in range(64): deep = [deep]
emit("cbor_ok", h(cbor2.dumps(deep, canonical=True)))
for bad in [
    "1817", "190017", "1a00000017", "1b0000000000000017",    # numbers in a longer head than needed
    "a2616201616102",                                         # keys out of order
    "a2616101616102",                                         # a key twice
    "a2626161016162" + "02",                                  # "aa" before "b": length first
    "9f01ff", "5f4161ff",                                     # indefinite lengths
    "f93c00", "fb3ff0000000000000",                          # floats
    "c11a5c2a6b00",                                           # a tag
    "f7", "f0", "f818",                                       # other simple values
    "62c328", "63eda080", "62c0af", "64f4908080",             # bad UTF-8: truncated, surrogate, overlong, > U+10FFFF
    "0000", "", "5803616263", "82", "a1",                     # trailing bytes, truncated input
]:
    emit("cbor_bad", bad if bad else "-")
emit("cbor_bad", h(cbor2.dumps([deep], canonical=True)))     # 66 levels


# --- Bundles, made by decpki itself, and checked by decpki's `verify`.
verify_module = sys.modules["decpki.verify"]  # the package exports a function of the same name


class Clock:
    """decpki's `verify` reads `time.time()`. The vectors fix the time, so both sides see it."""
    now = int(time.time())

    @staticmethod
    def time():
        return Clock.now


def outcome(path, did, pins, now):
    verify_module.time = Clock
    Clock.now = now
    try:
        return py_verify(path, did, trusted_validator_pubkeys=pins).outcome.name
    except BundleDecodeError:
        return "MALFORMED"
    except Exception:
        return "ERROR"


def strict_cbor(v, depth=0):
    """What the Rattle decoder accepts beyond canonical form: no floats, tags or odd simple values,
    integers in 64 bits, at most 64 nested containers."""
    if isinstance(v, bool) or v is None or isinstance(v, (bytes, str)):
        return True
    if isinstance(v, int):
        return -2 ** 64 <= v < 2 ** 64
    if isinstance(v, list):
        return depth < 64 and all(strict_cbor(x, depth + 1) for x in v)
    if isinstance(v, dict):
        return depth < 64 and all(strict_cbor(k, depth + 1) and strict_cbor(x, depth + 1) for k, x in v.items())
    return False


def in_schema(m):
    """The strict schema of bundle/src/schema.rt, written again here from decpki/bundle.py."""
    def is_int(v): return isinstance(v, int) and not isinstance(v, bool)
    def keys(d, names): return isinstance(d, dict) and set(d) == set(names) and all(isinstance(k, str) for k in d)
    def texts(v): return isinstance(v, list) and all(isinstance(x, str) for x in v)
    def opt_int(v): return v is None or is_int(v)
    def step(s): return keys(s, ["h", "s"]) and isinstance(s["h"], bytes) and s["s"] in ("left", "right")
    def identity(e):
        return (keys(e, ["did", "issued_at", "issued_by", "meta", "proof", "pubkey", "revoked_at", "valid_until"])
                and isinstance(e["did"], str) and is_int(e["issued_at"]) and texts(e["issued_by"])
                and isinstance(e["meta"], dict) and isinstance(e["pubkey"], bytes)
                and opt_int(e["revoked_at"]) and opt_int(e["valid_until"])
                and keys(e["proof"], ["leaf", "root", "siblings"]) and isinstance(e["proof"]["leaf"], bytes)
                and isinstance(e["proof"]["root"], bytes) and isinstance(e["proof"]["siblings"], list)
                and all(step(s) for s in e["proof"]["siblings"]))
    def sig(x): return keys(x, ["sig", "val_did", "val_pk"]) and isinstance(x["sig"], bytes) and isinstance(x["val_did"], str) and isinstance(x["val_pk"], bytes)
    return (keys(m, ["expires_at", "fmt_ver", "identities", "issued_at", "signatures", "snap_block", "snap_root", "threshold", "val_set"])
            and is_int(m["fmt_ver"]) and m["fmt_ver"] == 1 and all(is_int(m[k]) for k in ["expires_at", "issued_at", "snap_block", "threshold"])
            and isinstance(m["snap_root"], bytes) and texts(m["val_set"])
            and isinstance(m["identities"], list) and all(identity(e) for e in m["identities"])
            and isinstance(m["signatures"], list) and all(sig(x) for x in m["signatures"]))


def bundle_case(raw, did, pins, now_offset=0):
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(raw)
    now = int(time.time()) + now_offset
    py = outcome(f.name, did, pins, now)
    os.unlink(f.name)
    # Is the file canonical CBOR, re-encoded by cbor2? If not, the Rattle decoder may refuse it.
    try:
        m = cbor2.loads(raw)
        canonical = cbor2.dumps(m, canonical=True) == raw and strict_cbor(m)
        schema = canonical and in_schema(m)
    except Exception:
        canonical = schema = False
    pin_field = "-" if pins is None else ",".join(p.hex() for p in pins) or "none"
    emit("bundle", h(raw), h(did.encode()), pin_field, str(now), py, "1" if canonical else "0", "1" if schema else "0")


validators = [ValidatorNode.generate(f"did:val:{n}") for n in ["alpha", "beta", "gamma", "delta", "eps"]]
for size in [0, 1, 2, 3, 5, 8]:
    log = IdentityLog.empty()
    for i in range(size):
        rec = IdentityRecord(did=f"did:svc:{rng.randrange(10**6)}-{i}", public_key=os.urandom(32),
                             issued_at=0, issued_by=[], metadata={"role": "web", "n": i} if i % 2 else {})
        register_identity(log, rec, validators[:3], threshold=2)
    if size:
        log._records[0].revoked_at = 12345
    raw = generate_bundle(log, validators[:3], threshold=2, grace_seconds=3600)
    dids = [r.did for r in log._records] + ["did:svc:missing"]
    pk = [v.public_key for v in validators]
    for did in dids:
        bundle_case(raw, did, None)
        bundle_case(raw, did, pk[:3])
        bundle_case(raw, did, pk[:1])              # one pinned key, threshold 2: quorum failure
        bundle_case(raw, did, pk[3:])              # no pinned key signed
    # Expired: the same log, with a bundle that expired a minute ago.
    stale = generate_bundle(log, validators[:3], threshold=2, grace_seconds=-60)
    bundle_case(stale, dids[0], pk[:3])
    # The edge of expiry: EXPIRED when expires_at <= now.
    expires = cbor2.loads(raw)["expires_at"]
    for delta in (-1, 0, 1):
        bundle_case(raw, dids[0], pk[:3], expires + delta - int(time.time()))
    # Validators that sign a bad tree (INVALID at step 4), or a bad proof (INVALID at step 6).
    if cbor2.loads(raw)["identities"]:
        for change in ["record", "proof"]:
            m = cbor2.loads(raw)
            if change == "record":
                m["identities"][0]["pubkey"] = b"\x22" * 32
            else:
                m["identities"][0]["proof"]["siblings"] = [{"h": b"\x33" * 32, "s": "left"}]
            m["signatures"] = []
            signed = cbor2.dumps(m, canonical=True)
            m["signatures"] = [{"sig": v.sign(signed), "val_did": v.did, "val_pk": v.public_key}
                               for v in validators[:3]]
            resigned = cbor2.dumps(m, canonical=True)
            for did in dids:
                bundle_case(resigned, did, pk[:3])
    # Tampering: flip one bit anywhere, many times.
    for _ in range(120):
        bad = bytearray(raw)
        bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
        bundle_case(bytes(bad), dids[0], pk[:3] if rng.random() < 0.5 else None)

# The forgery: no signature, threshold 0, pinned keys. Before decpki added its floor, the Python
# said VALID. The bundle case checks that both refuse it now; the forged case checks floor 0 and 1.
rec = IdentityRecord(did="did:evil", public_key=b"\x11" * 32, issued_at=1, issued_by=[])
leaf = serialise_record(rec)
tree = build_tree([leaf])
ident = {"did": rec.did, "issued_at": 1, "issued_by": [], "meta": {}, "pubkey": rec.public_key,
         "revoked_at": None, "valid_until": None,
         "proof": {"leaf": _leaf_hash(leaf), "root": get_root(tree), "siblings": get_proof(tree, 0)}}
forged = cbor2.dumps({"expires_at": int(time.time()) + 3600, "fmt_ver": 1, "identities": [ident], "issued_at": 0,
                      "signatures": [], "snap_block": 1, "snap_root": get_root(tree), "threshold": 0,
                      "val_set": []}, canonical=True)
bundle_case(forged, "did:evil", [validators[0].public_key])
emit("forged", h(forged), h(b"did:evil"), validators[0].public_key.hex(), str(int(time.time())))

with open(sys.argv[2], "w") as f:
    f.write("\n".join(lines) + "\n")
print(f"{len(lines)} vectors")
