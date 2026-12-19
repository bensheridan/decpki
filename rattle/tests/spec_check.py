#!/usr/bin/env python3
"""Runs the specs. Each function below is a line-by-line copy of a definition in an AnTT spec, with
the same name, so that a reader can compare the two. Running them against hashlib and OpenSSL
checks that the specs say what they mean to: the specs are the part of a proof that you trust.

Usage: python3 tests/spec_check.py
"""
import hashlib
import json
import pathlib
import random

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

root = pathlib.Path(__file__).resolve().parent.parent


def antt_list(name):
    """The numbers of a list in sha2/specs/Constants.antt."""
    text = (root / "sha2/specs/Constants.antt").read_text()
    body = text.split(f"{name} =\n", 1)[1].split("]", 1)[0]
    return [int(x, 16) for x in body.replace("[", "").replace("\n", "").split(",")]


def antt_number(name):
    text = (root / "curve25519/specs/Constants.antt").read_text()
    return int(text.split(f"{name} = ", 1)[1].split("\n", 1)[0])


# ---- sha2/specs/Bytes.antt
def be(n, x):
    return [] if n == 0 else be(n - 1, x // 256) + [x % 256]

def from_be(bytes_):
    acc = 0
    for b in bytes_:
        acc = acc * 256 + b
    return acc

def words(n, k, bytes_):
    return [] if n == 0 else [from_be(bytes_[:k])] + words(n - 1, k, bytes_[k:])

def unwords(k, ws):
    return [b for w in ws for b in be(k, w)]

def pad(block, size, message):
    zeros = (block - (len(message) + 1 + size) % block) % block
    return message + [0x80] + [0] * zeros + be(size, 8 * len(message))


# ---- sha2/specs/Sha256.antt and Sha512.antt, with the word size as a parameter.
def sha2(bits, rot, k, h0, block, size, out_words, extra):
    mod = 2 ** bits
    add = lambda x, y: (x + y) % mod
    rotr = lambda x, n: (x // 2 ** n) | ((x * 2 ** (bits - n)) % mod)
    notw = lambda x: mod - 1 - x
    ch = lambda x, y, z: (x & y) ^ (notw(x) & z)
    maj = lambda x, y, z: (x & y) ^ (x & z) ^ (y & z)
    S0 = lambda x: rotr(x, rot[0]) ^ rotr(x, rot[1]) ^ rotr(x, rot[2])
    S1 = lambda x: rotr(x, rot[3]) ^ rotr(x, rot[4]) ^ rotr(x, rot[5])
    s0 = lambda x: rotr(x, rot[6]) ^ rotr(x, rot[7]) ^ (x // 2 ** rot[8])
    s1 = lambda x: rotr(x, rot[9]) ^ rotr(x, rot[10]) ^ (x // 2 ** rot[11])

    def extend(n, w):
        while n:
            t = len(w)
            w = w + [add(add(add(s1(w[t - 2]), w[t - 7]), s0(w[t - 15])), w[t - 16])]
            n -= 1
        return w

    def round_(v, kw):
        temp1 = add(add(add(v[7], S1(v[4])), ch(v[4], v[5], v[6])), kw)
        temp2 = add(S0(v[0]), maj(v[0], v[1], v[2]))
        return [add(temp1, temp2), v[0], v[1], v[2], add(v[3], temp1), v[4], v[5], v[6]]

    def rounds(v, ks, ws):
        for kk, ww in zip(ks, ws):
            v = round_(v, add(kk, ww))
        return v

    def compress(h, blk):
        return [add(a, b) for a, b in zip(h, rounds(h, k, extend(extra, words(16, bits // 8, blk))))]

    def digest(message):
        padded = pad(block, size, message)
        h = h0
        for i in range(len(padded) // block):
            h = compress(h, padded[block * i:block * (i + 1)])
        return unwords(bits // 8, h)
    return digest


sha256 = sha2(32, [2, 13, 22, 6, 11, 25, 7, 18, 3, 17, 19, 10], antt_list("K256"), antt_list("H256"), 64, 8, 8, 48)
sha512 = sha2(64, [28, 34, 39, 14, 18, 41, 1, 8, 7, 19, 61, 6], antt_list("K512"), antt_list("H512"), 128, 16, 8, 64)

rng = random.Random(7)
for n in list(range(0, 140)) + [255, 256, 1000]:
    m = list(rng.randbytes(n))
    assert bytes(sha256(m)) == hashlib.sha256(bytes(m)).digest(), n
    assert bytes(sha512(m)) == hashlib.sha512(bytes(m)).digest(), n
print("sha2 specs: agree with hashlib")

# ---- curve25519/specs/Field.antt
P = 2 ** 255 - 19
le = lambda bs: sum(b << (8 * i) for i, b in enumerate(bs))
le_bytes = lambda n, x: [(x >> (8 * i)) & 255 for i in range(n)]
fadd = lambda a, b: (a + b) % P
fneg = lambda a: (P - a % P) % P
fsub = lambda a, b: (a + fneg(b)) % P
fmul = lambda a, b: a * b % P

def pow_bits(k, b, e):
    if k == 0:
        return 1
    rest = pow_bits(k - 1, b * b % P, e // 2)
    return b * rest % P if e % 2 == 1 else rest

fpow = lambda b, e: pow_bits(256, b % P, e)
finv = lambda a: fpow(a, P - 2)

# ---- curve25519/specs/Curve.antt
D, SQRT_M1, L = antt_number("D"), antt_number("SQRT_M1"), antt_number("L")
B = (antt_number("BASE_X"), antt_number("BASE_Y"))
O = (0, 1)

def padd(p, q):
    t = fmul(D, fmul(fmul(p[0], q[0]), fmul(p[1], q[1])))
    return (fmul(fadd(fmul(p[0], q[1]), fmul(p[1], q[0])), finv(fadd(1, t))),
            fmul(fadd(fmul(p[1], q[1]), fmul(p[0], q[0])), finv(fsub(1, t))))

pneg = lambda p: (fneg(p[0]), p[1])

def ladder(i, n, p, acc):
    while i:
        i -= 1
        twice = padd(acc, acc)
        acc = padd(twice, p) if (n // 2 ** i) % 2 == 1 else twice
    return acc

smul = lambda n, p: ladder(256, n, p, O)
encode = lambda p: le_bytes(32, p[1] + 2 ** 255 * (p[0] % 2))

def recover(y, sign):
    u = fsub(fmul(y, y), 1)
    v = fadd(fmul(D, fmul(y, y)), 1)
    x0 = fmul(fmul(u, fpow(v, 3)), fpow(fmul(u, fpow(v, 7)), (P - 5) // 8))
    vxx = fmul(v, fmul(x0, x0))
    pick = lambda x: None if (x == 0 and sign == 1) else ((x if x % 2 == sign else fneg(x)), y)
    return pick(x0) if vxx == u else (pick(fmul(x0, SQRT_M1)) if vxx == fneg(u) else None)

def decode(bytes_):
    n = le(bytes_)
    y = n % 2 ** 255
    return recover(y, n // 2 ** 255) if len(bytes_) == 32 and y < P else None

# ---- curve25519/specs/Ed25519.antt
def verify(public_key, message, signature):
    r = signature[:32]
    s = le(signature[32:])
    k = le(sha512(r + public_key + message)) % L
    if not (len(public_key) == 32 and len(signature) == 64 and s < L):
        return False
    a = decode(public_key)
    return a is not None and encode(padd(smul(s, B), smul(k, pneg(a)))) == r

assert fpow(D, (P - 1) // 2) == P - 1 and fmul(SQRT_M1, SQRT_M1) == P - 1   # Group.antt's facts
assert D == fmul(P - 121665, finv(121666))
for i in range(12):
    sk = Ed25519PrivateKey.generate()
    pk = list(sk.public_key().public_bytes_raw())
    msg = list(rng.randbytes(rng.randrange(40)))
    sig = list(sk.sign(bytes(msg)))
    bad = sig[:]
    bad[rng.randrange(64)] ^= 1
    for s_ in (sig, bad):
        try:
            Ed25519PublicKey.from_public_bytes(bytes(pk)).verify(bytes(s_), bytes(msg))
            expected = True
        except Exception:
            expected = False
        assert verify(pk, msg, s_) == expected
print("Ed25519 spec: agrees with OpenSSL")
