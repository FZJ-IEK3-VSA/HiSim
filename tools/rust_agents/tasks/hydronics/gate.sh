#!/usr/bin/env bash
# The gate of the hydronics task, run by run_agent.py in a fresh container that sees the agent's
# /workspace/rust read-only and /task/holdout. Exit 0 accepts the twin, anything else refuses it.
# Every check prints a line starting with GATE so the log reads as a verdict.
set -uo pipefail

CRATE=/workspace/rust/hisim-hydronics
BUILD=/tmp/gate
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/Cargo.toml" ] || fail "no crate at $CRATE"
[ -d /task/holdout ] && [ -f /task/holdout/cases.py ] || fail "the held-out cases are not visible to the gate"

# What the twin must not contain: unsafe code, or a call back into Python's HiSim.
if grep -rnE '\bunsafe\b' "$CRATE/src"; then fail "the crate uses unsafe"; fi
if grep -rnE 'PyModule::import|\.import\(|import_bound|"hisim(\.|")' "$CRATE/src"; then fail "the crate imports a Python module"; fi
echo "GATE ok: no unsafe, no Python imports"

rm -rf "$BUILD" && cp -r "$CRATE" "$BUILD" && cd "$BUILD" || fail "cannot copy the crate"
export CARGO_TARGET_DIR=/tmp/gate-target
cargo clippy --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --quiet || fail "cargo test"
echo "GATE ok: cargo test"
maturin build --release --quiet --out /tmp/gate-wheels || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_hydronics-*.whl || fail "wheel install"
echo "GATE ok: wheel built"

# A seed drawn now (run_agent.py passes GATE_SEED and records it), more cases, and the held-out families. The
# agent can read this file, so nothing in it may be a fixed value the twin could be tuned to.
SEED="${GATE_SEED:-$(python -c 'import secrets; print(secrets.randbelow(2**31))')}"
echo "GATE seed $SEED"
PYTHONPATH="/tmp/gate-site:${PYTHONPATH:-}" python /task/check_twin.py --seed "$SEED" --cases 200000 --json /logs/gate_check.json \
    || fail "check_twin.py with the held-out cases"
echo "GATE PASS"
