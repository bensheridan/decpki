# decpki's verifier in Rattle

This is decpki's offline bundle check (`decpki/verify.py`), rewritten in
[Rattle](https://github.com/anthropics/rattle). It includes the crypto, written in Rattle too:
SHA-256, SHA-512, the field and the curve, Ed25519, and canonical CBOR. Each function has a
contract that ties it to a short spec in AnTT. The goal is a verifier whose x86 executable is
proved to give the outcome that the spec says, for every input. That covers the bundle file, the
DID, the pinned keys and the time.

**Status: a sketch. It has not been compiled by Rattle, and the proofs are not finished.** It does
run, as plain Rust with the contracts stripped out. In that form it gives the same answers as
hashlib, OpenSSL, cbor2 and decpki's own Python on every test vector (see [Testing](#testing)).
[PROOF-STATUS.md](PROOF-STATUS.md) lists what is written and what is still open.

## The theorem

The top-level contract is on `bundle::verify` ([bundle/src/lib.rt](bundle/src/lib.rt)):

```rattle
pub fn verify(raw: &[u8], did: &[u8], trust: &Trust, min_quorum: u64, now: i128) -> Outcome
    ensures { twin.Verdict raw.now did.now trust.now min_quorum now result }
```

`Verdict` ([bundle/specs/Verify.antt](bundle/specs/Verify.antt)) says one of two things:

- `raw` is the encoding of a canonical CBOR value, and the result is what `judge` gives for it.
  `judge` follows the six steps of the Python's `verify` in order: signatures, quorum, expiry,
  Merkle root, DID lookup, inclusion proof. A value outside the strict schema is `Malformed`.
- Or no canonical value encodes to `raw`, and the result is `Malformed`.

The crate is `#![total]`, so it is also proved never to panic and always to terminate. The only
ways it can fail are running out of stack or heap.

Under that, each building block has its own contract:

| Crate | Contract | Spec |
|---|---|---|
| [sha2](sha2) | `sha256(data) ≡ spec.sha256 data`, and the same for SHA-512 | FIPS 180-4, as written: padding, schedule, rounds |
| [curve25519](curve25519) | `verify(pk, msg, sig) ≡ spec.verify pk msg sig` | RFC 8032 5.1.7 in affine coordinates, with a field inverse in each addition |
| [cbor](cbor) | `decode(bytes)` returns the canonical value whose encoding is `bytes`, or proves there is none | Only the *encoder*: the decoder has no spec of its own |
| [bundle](bundle) | the theorem above | The twin of `verify.py`, plus the Merkle tree and the schema |

The interesting part of the proof is the gap between the spec and the code. The spec does affine
point addition with a field inverse on every add. The code uses 51-bit limbs, `u128` products and
extended-coordinate formulas (add-2008-hwcd-3). Proving them equal takes the real mathematics:

- the formulas are complete because d is not a square;
- p is prime, so Fermat's little theorem gives the inverse;
- folding 2^255 back in as 19 is correct.

These are stated as lemmas in [curve25519/proofs/Group.antt](curve25519/proofs/Group.antt). The
facts about particular numbers (d is a non-square, √−1 squared is −1, B is on the curve) are
written so that they should check by evaluation.

## A bug this found in decpki (fixed)

The Python read the quorum threshold from the bundle and from nowhere else. An attacker can write
a bundle with `threshold: 0`, no signatures and any identity they like. `verify` returned VALID for
it, **even with `--trusted-key` pinned**, because zero signatures meets a threshold of zero.
`tests/gen_vectors.py` builds this forged bundle.

The Rattle version takes `min_quorum` from the client: the quorum needed is the larger of that and
the bundle's threshold. The CLI's default is 1. decpki now does the same (PR #1, merged as
6e0d022): `verify` and `verify_bundle_integrity` take `min_quorum`, default 1, and the CLI
has `--min-quorum`. The tests compare the two with a floor of 1, and also check that a floor of 0
accepts the forgery, as the old Python did. `tests/run.sh` needs a decpki checkout with that fix.

## How it differs from the Python, on purpose

- **Strict input.** The Python decodes any CBOR and re-encodes it before checking signatures, and
  it ignores keys it doesn't read. The Rattle verifier accepts only canonical CBOR (shortest
  heads, sorted keys, no floats or tags) in the exact schema that `bundle.py` writes. Anything
  else is `Malformed`. This makes "what was signed" a simple fact to state: the bundle's own map
  with `signatures` set to `[]`. Bundles that decpki writes are never affected. Of the 889
  bundle vectors, 42 are corrupted bundles that the Python decodes and the Rattle verifier
  refuses. The Python's answer for those was NOT_FOUND, QUORUM_FAILURE or TAMPERED, never VALID.
- **Ed25519 keys whose y is not below p** are rejected, as RFC 8032 says. OpenSSL accepts them.
  Validator keys made by `cryptography` never have this form.
- **`--trusted-key`** takes hex only. The Python also accepts a path to a key file.

## Layout

```
sha2/         SHA-256 and SHA-512           src/*.rt, specs/*.antt, proofs/*.antt
curve25519/   field, scalars, points, Ed25519 verification
cbor/         strict canonical decoder, encoder, UTF-8
bundle/       schema, Merkle tree, verify: the twin of decpki/verify.py
cli/          decpki_verify: the command line, proved safe, no contract
tools/        gen_constants.py (every constant is generated, none typed), to_rust.py
tests/        spec_check.py, gen_vectors.py, harness/, run.sh
```

There are about 1,800 lines of Rattle, 870 lines of spec and 430 lines of proof scaffolding.

## Building

You need a checkout of `anthropics/rattle` beside the decpki checkout (see `MODULE.bazel`), and the Rattle
compiler built as its README says. That takes 4 to 6 hours and 32 GiB of memory, on x86-64 Linux
with AVX2. Then:

```bash
bazel build //cli:decpki_verify
```

```bash
bazel run //bundle:bundle.dev
```

The first builds and proves everything. The second only rechecks what changed, and is the loop
to use while working on the proofs. To run without proofs, build with
`rattle build --unproved`, as Rattle's README shows.

## Testing

```bash
rattle/tests/run.sh .
```

This needs cargo, and Python with `cbor2` and `cryptography`. No Rattle compiler is needed:

1. `spec_check.py` translates the specs line by line into Python and runs them. The SHA-2 specs
   agree with hashlib, and the Ed25519 spec agrees with OpenSSL. The specs are the part of a
   proof that you have to trust, so this check matters.
2. `to_rust.py` deletes the contracts and ghost code and leaves every line of code as it is. The
   result is a Rust workspace. Rust's debug build panics on overflow and on out-of-bounds
   indices, which Rattle would make you prove impossible. None fired.
3. `gen_vectors.py` writes 2,935 vectors:
   - SHA-2 at every padding boundary;
   - 1,100 Ed25519 cases, including corrupted signatures, S ≥ L, wrong lengths and keys with a
     small-order part;
   - canonical and non-canonical CBOR;
   - about 850 bundles generated by decpki: valid, expired at the exact boundary, under-signed,
     signed over a bad tree, or with one random bit flipped.

   For every bundle, decpki's `verify` decides the expected outcome, with a floor of 1 on both sides.

All vectors pass, across four random seeds. Planting a bug shows the tests can catch one. Each of
these mutants failed: skipping the final reduction mod L, accepting a non-minimal CBOR head, and
`<` for `<=` on expiry.
