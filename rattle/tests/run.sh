#!/bin/bash
# Tests the Rattle code without a Rattle compiler: strips the contracts to plain Rust, and runs it
# against vectors from hashlib, cryptography (OpenSSL), cbor2 and decpki's own Python.
#
#   tests/run.sh PATH_TO_DECPKI_CHECKOUT
#
# Needs cargo, and Python with cbor2 and cryptography.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
decpki="$(cd "${1:?usage: tests/run.sh PATH_TO_DECPKI_CHECKOUT}" && pwd)"
work="${TMPDIR:-/tmp}/decpki-rattle-mirror"
python3 -I "$here/tests/spec_check.py"
python3 -I "$here/tools/to_rust.py" "$work"
python3 -I "$here/tests/gen_vectors.py" "$decpki/src" "$work/vectors.txt"
(cd "$work" && cargo build --offline -q)
"$work/target/debug/harness" < "$work/vectors.txt"
