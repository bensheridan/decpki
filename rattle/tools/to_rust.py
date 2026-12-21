#!/usr/bin/env python3
"""Turns the Rattle crates into a plain Rust workspace, for testing the code without a Rattle
compiler. It deletes what only the prover reads (contracts, ghost code, `Model` impls, Rattle's
attributes) and keeps every line of code as it is, so the Rust build runs the same algorithm.
Rust's debug build also panics on overflow and on out-of-bounds indices, which in Rattle are proof
obligations, so a passing test is weak evidence that those obligations hold.

Usage: python3 tools/to_rust.py OUT_DIR
"""
import pathlib
import re
import sys

CRATES = {"sha2": [], "cbor": [], "curve25519": ["sha2"], "bundle": ["sha2", "cbor", "curve25519"]}


def skip_braces(text, i):
    """The index after the balanced {...} that starts at text[i]."""
    assert text[i] == "{", text[i:i + 40]
    depth = 0
    while True:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1


def strip(text):
    out, i = [], 0
    patterns = [
        re.compile(r"[ \t]*ghost \{"),                                   # ghost { use ... };
        re.compile(r"[ \t]*prove! \{"),                                  # prove! { ... };
        re.compile(r"[ \t]*(requires|ensures|always)( [\w-]+)? \{"),      # contract clauses
        re.compile(r"[ \t]*ghost [\w-]+: \{"),                           # ghost fields
        re.compile(r"impl Model for \w+ \{"),                            # models
    ]
    while i < len(text):
        line_start = i == 0 or text[i - 1] == "\n"
        hit = None
        if line_start:
            for p in patterns:
                m = p.match(text, i)
                if m:
                    hit = m
                    break
        if hit:
            j = skip_braces(text, hit.end() - 1)
            while j < len(text) and text[j] in ";,":
                j += 1
            if j < len(text) and text[j] == "\n":
                j += 1
            i = j
            continue
        out.append(text[i])
        i += 1
    text = "".join(out)
    text = re.sub(r"^\s*#!?\[(total|never_panics|unconfined|partial|targets\([^)]*\))\]\n", "", text, flags=re.M)
    text = re.sub(r"^\s*#\[derive\(Drop\)\]\n", "", text, flags=re.M)
    text = re.sub(r"^use std::marker::Model;\n", "", text, flags=re.M)
    return "#![allow(unused_labels, dead_code, unused_variables)]\n" + text if "lib" in text[:0] else text


def main():
    root = pathlib.Path(__file__).resolve().parent.parent
    out = pathlib.Path(sys.argv[1]).resolve()
    members = []
    for crate, deps in CRATES.items():
        dst = out / crate
        (dst / "src").mkdir(parents=True, exist_ok=True)
        for src in (root / crate / "src").glob("*.rt"):
            body = strip(src.read_text())
            if src.stem == "lib":
                body = "#![allow(unused_labels, dead_code, unused_variables, unused_imports)]\n" + body
            (dst / "src" / (src.stem + ".rs")).write_text(body)
        dep_lines = "".join(f'{d} = {{ path = "../{d}" }}\n' for d in deps)
        (dst / "Cargo.toml").write_text(
            f'[package]\nname = "{crate}"\nversion = "0.0.0"\nedition = "2021"\n\n[dependencies]\n{dep_lines}')
        members.append(crate)
    harness = root / "tests" / "harness"
    members.append("harness")
    (out / "harness").mkdir(exist_ok=True)
    (out / "harness" / "src").mkdir(exist_ok=True)
    (out / "harness" / "src" / "main.rs").write_text((harness / "main.rs").read_text())
    (out / "harness" / "Cargo.toml").write_text(
        '[package]\nname = "harness"\nversion = "0.0.0"\nedition = "2021"\n\n[dependencies]\n'
        + "".join(f'{c} = {{ path = "../{c}" }}\n' for c in CRATES))
    (out / "Cargo.toml").write_text(
        "[workspace]\nresolver = \"2\"\nmembers = [" + ", ".join(f'"{m}"' for m in members) + "]\n\n"
        "[profile.dev]\noverflow-checks = true\nopt-level = 1\n")


if __name__ == "__main__":
    main()
