# Proof status

Nothing here has been run through Rattle. Bootstrapping the compiler needs 32 GiB of memory and the
machine this was written on had 15. Building the standalone AnTT checker was also blocked in that
session. So every `.rt` contract and `.antt` file was written from Rattle's guide, reference and
examples, without a checker. Expect the first `bazel run //…:….dev` to report:

- **Wrong generated names.** The modules `given` and `needs` are generated, and the names used
  here, like `sha256-compress-given` and `field-impl-Fe-pow-given`, are guesses from the
  examples. The guide says to copy names from the compiler's output, and that is the first job.
- **Syntax slips in AnTT**, such as wildcard clauses after constructor clauses, record syntax for
  generated structs, and `elim` on a field.
- **Goals the default tactic leaves open.** That is normal: the guide expects about twenty runs
  per crate.

What *has* been checked: the code runs as plain Rust and agrees with independent implementations,
and the specs, translated to Python, agree with hashlib and OpenSSL (README, "Testing").

## By crate

Each crate has three parts: the code and its contracts, its specs, and its loop invariants. The
code and contracts are written, the specs are written and tested by translation, and the loop
invariants are drafted. What is left in each is below.

### sha2

Open lemmas in [proofs/Padding.antt](sha2/proofs/Padding.antt): hashing is a left fold, so it
splits at the block where the whole blocks end, and the tail is `pad`'s last one or two blocks.
These are list lemmas by induction, and likely easy. Then each round function has to meet the
spec's, which `with_powers` and `bit_laws` should mostly handle.

### curve25519

This is the big job. Open lemmas in [proofs/Group.antt](curve25519/proofs/Group.antt), hardest
first:

1. **p is prime** (`p-is-prime`). This needs a primality certificate (Pratt or Pocklington) for
   2^255 − 19, checked by evaluation, plus the certificate's soundness theorem. Mathlib in AnTT
   may have the theorem. This lemma is what makes `finv` an inverse (`fermat`).
2. **Completeness** (`complete`, `closed`). Bernstein and Lange's theorem 3.3: since d is not a
   square and −1 is, the denominators 1 ± d·x1·x2·y1·y2 are never 0 on the curve. The proof is a
   page of algebra in a field.
3. **The extended formulas** (`hwcd3`). add-2008-hwcd-3 computes the affine sum: a polynomial
   identity once the denominators are non-zero. AnTT's `lib/solver` has a ring normaliser.
4. **The limbs.** `Fe::mul`'s 25 products with 2^255 folded in as 19 (`fold-19`), and the bounds
   that keep limbs below 2^52. This is arithmetic for `omega` and `grind`, but large: split `mul`
   into one lemma per output limb.
5. **Constants** (`d-is-not-square`, `sqrt-m1-squared`, `base-on-curve`). These are written as
   `refl`, which should work because `fpow` squares from the low bit, about 256 steps on 255-bit
   numbers.

No group law is needed. The spec's scalar multiplication is double-and-add over the bits, which
is what the code does. `[S]B` and `[k](−A)` are computed separately and then added, so the proof
never needs associativity, which is the hard part of the Edwards group law.

### cbor

Open lemmas in [proofs/Unique.antt](cbor/proofs/Unique.antt): canonical encodings are
prefix-free and injective. These give the `None` side of `decode`'s contract, that there is no
other value. The `Some` side, that the value encodes to the input, follows from each step's
contract without them. Also needed: `item` recurses on less input (its size, in
`Invariants.antt`), and a recursive enum needs `Value-impl-Drop-drop-size` for total code.

### bundle

What is left here is mostly bookkeeping: each step's contract against the twin in `Verify.antt`.
Two places to watch. First, `by_did`'s insertion sort is stated as the twin's own insertion
sort, not as "a stable sort". The proof doesn't need the general fact, and the tests compare
against Python's `sorted`. Second, `encode_edited` has to meet `encode (edit …)`, which uses
canonical maps having each key once.

## What the proof covers, and what you still trust

Once it is checked, the executable is proved to return what `Verdict` says. The assumptions are:

- the specs: FIPS 180-4, RFC 8032, canonical CBOR, and the twin of `verify.py`;
- Rattle's trusted base: its frontend from source to MIR, AnTT's checker, and the x86 and Linux
  model (see Rattle's `THREAT_MODEL.md`);
- that the twin is the Python. That is tested, not proved, because the Python has no formal
  semantics.

The CLI has no contract of its own. It reads arguments, the file and the clock, and prints the
outcome.
