#!/usr/bin/env bash
# Everything CI checks. Works offline: outside libraries are in vendor/.
set -euo pipefail
cd "$(dirname "$0")"
bash -n install.sh
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked --offline -- -D warnings
cargo test --workspace --locked --offline
