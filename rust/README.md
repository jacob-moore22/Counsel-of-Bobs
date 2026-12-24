# bobs: the Rust version

Being built next to the Python board, which keeps working until this one replaces it.

- `./check.sh` runs everything CI runs: formatting, lints and tests. It works offline, because outside libraries are in `vendor/`.
- Each crate in `crates/` has one job. What it may depend on is listed in `crates/bobs/tests/architecture.rs`, and a test enforces it.
- Outside libraries are `serde`, `serde_json`, `libc`, `ed25519-dalek` and `sha2`, plus what those need. Adding another is a decision for the owner.
