//! Runs the Rust mirror of the Rattle code (tools/to_rust.py) on tests/gen_vectors.py's vectors.

use bundle::{verify, Outcome, Trust};
use std::io::Read;

fn unhex(s: &str) -> Vec<u8> {
    if s == "-" {
        return Vec::new();
    }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn name(o: Outcome) -> &'static str {
    match o {
        Outcome::Valid => "VALID",
        Outcome::NotFound => "NOT_FOUND",
        Outcome::Expired => "EXPIRED",
        Outcome::Tampered => "TAMPERED",
        Outcome::Invalid => "INVALID",
        Outcome::QuorumFailure => "QUORUM_FAILURE",
        Outcome::Malformed => "MALFORMED",
    }
}

fn main() {
    let mut text = String::new();
    std::io::stdin().read_to_string(&mut text).unwrap();
    let (mut passed, mut failed, mut stricter) = (0, 0, 0);
    let mut fail = |what: String| {
        failed += 1;
        if failed <= 20 {
            eprintln!("FAIL {what}");
        }
    };
    for line in text.lines() {
        let f: Vec<&str> = line.split(' ').collect();
        match f[0] {
            "sha256" => {
                if sha2::sha256(&unhex(f[1])).to_vec() == unhex(f[2]) { passed += 1 } else { fail(format!("sha256 len {}", f[1].len() / 2)) }
            }
            "sha512" => {
                if sha2::sha512(&unhex(f[1])).to_vec() == unhex(f[2]) { passed += 1 } else { fail(format!("sha512 len {}", f[1].len() / 2)) }
            }
            "ed25519" => {
                let ok = curve25519::verify(&unhex(f[1]), &unhex(f[2]), &unhex(f[3]));
                if ok == (f[4] == "1") { passed += 1 } else { fail(format!("ed25519 {line:.80} got {ok}")) }
            }
            "ed25519_noncanonical_key" => {
                // RFC 8032 refuses these keys; check that the decoder does.
                if curve25519::Point::decode(&unhex(f[1]).try_into().unwrap()).is_none() { passed += 1 } else { fail(format!("accepted non-canonical key {}", f[1])) }
            }
            "cbor_ok" => {
                let raw = unhex(f[1]);
                match cbor::decode(&raw) {
                    Some(v) => {
                        let mut out = Vec::new();
                        cbor::encode(&v, &mut out);
                        if out == raw { passed += 1 } else { fail(format!("cbor re-encode {}", f[1])) }
                    }
                    None => fail(format!("cbor refused canonical {}", f[1])),
                }
            }
            "cbor_bad" => {
                if cbor::decode(&unhex(f[1])).is_none() { passed += 1 } else { fail(format!("cbor accepted {}", f[1])) }
            }
            "bundle" => {
                let pins: Option<Vec<Vec<u8>>> = match f[3] {
                    "-" => None,
                    "none" => Some(Vec::new()),
                    list => Some(list.split(',').map(unhex).collect()),
                };
                let trust = match &pins { None => Trust::Embedded, Some(p) => Trust::Pinned(p) };
                let now: i128 = f[4].parse().unwrap();
                let got = name(verify(&unhex(f[1]), &unhex(f[2]), &trust, 1, now));
                // A floor of 1, the default on both sides since decpki's quorum fix (PR #1).
                // Bundles that aren't canonical CBOR, or are outside the strict schema, are refused on
                // purpose. The Python's answer is what the Rattle code must give for all others.
                let (python, canonical, schema) = (f[5], f[6] == "1", f[7] == "1");
                let expected = if canonical && schema { python } else { "MALFORMED" };
                if got == expected {
                    passed += 1;
                    if expected != python {
                        stricter += 1;
                    }
                } else {
                    fail(format!("bundle: python {python}, rattle {got}, expected {expected}"));
                }
            }
            "forged" => {
                let pins = vec![unhex(f[3])];
                let now: i128 = f[4].parse().unwrap();
                let (raw, did) = (unhex(f[1]), unhex(f[2]));
                let as_python = verify(&raw, &did, &Trust::Pinned(&pins), 0, now);
                let with_floor = verify(&raw, &did, &Trust::Pinned(&pins), 1, now);
                if as_python == Outcome::Valid && with_floor == Outcome::QuorumFailure { passed += 1 } else {
                    fail(format!("forged: floor 0 {}, floor 1 {}", name(as_python), name(with_floor)))
                }
            }
            other => panic!("unknown vector {other}"),
        }
    }
    println!("{passed} passed ({stricter} of them bundles that only the Python accepts, refused on purpose), {failed} failed");
    std::process::exit(if failed == 0 { 0 } else { 1 });
}
