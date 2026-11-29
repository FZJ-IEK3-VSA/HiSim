#!/usr/bin/env bash
# The gate of the wiring_rules task, run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only. Exit 0 accepts the crate. Every check prints a line starting with GATE.
#
# What accepts the wiring rules computed from a constructed system (roadmap/rust_ideas/renovisor_rust_engine_spec.md
# §4.8, bead 4fhq.50): the build is clean and every case of tests/test_rust_wiring_rules.py on the Rust crate, none
# skipped: the findings of all 23 golden setups and of every broken file of the corpus equal to what Python's wiring
# rules find in the real build, ten times the visible number of generated systems, the refusal of a malformed file;
# and every case of tests/test_rust_wiring_plan.py and tests/test_rust_wiring.py, the plan and the loop plan the crate
# already computes.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "/workspace/rust/hisim-wiring/src/lib.rs" ] || fail "no source in rust/hisim-wiring"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes one crate and nothing else under rust/: its PyO3 module, the shared crates and the workspace
# manifest are written by people and Opus.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/hisim-wiring/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its crate: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust/hisim-wiring; then
    fail "the crate silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the crate changed, size limits not silenced"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
if cargo tree --quiet -p hisim-wiring -e normal | grep -q pyo3; then fail "hisim-wiring depends on pyo3"; fi
echo "GATE ok: hisim-wiring does not depend on pyo3"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
(cd python/hisim-rust-wiring && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_wiring-*.whl || fail "wheel install"
# The golden cases build setups, and a build needs a writable cache directory: the suite clears HISIM_CACHE_*
# (tests/conftest.py), so a build uses the default hisim/inputs/cache, which the read-only checkout cannot hold. The
# tests run in a writable copy whose default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_wiring" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd "$WORKSPACE" || fail "no workspace"
export HISIM_WIRING_REQUIRED=1 HISIM_WIRING_IMPLEMENTATIONS=rust HISIM_WIRING_GENERATED_SYSTEMS=2000
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_wiring.py > /logs/gate_tests_loop_plan.txt 2>&1
summary=$(tail -1 /logs/gate_tests_loop_plan.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "tests/test_rust_wiring.py: $summary (report: /logs/gate_tests_loop_plan.txt)"
echo "GATE ok: tests/test_rust_wiring.py ($summary)"

export HISIM_WIRING_PLAN_REQUIRED=1 HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust HISIM_WIRING_PLAN_GENERATED=3000
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_wiring_plan.py > /logs/gate_tests_plan.txt 2>&1
summary=$(tail -1 /logs/gate_tests_plan.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "tests/test_rust_wiring_plan.py: $summary (report: /logs/gate_tests_plan.txt)"
echo "GATE ok: tests/test_rust_wiring_plan.py ($summary)"

export HISIM_WIRING_RULES_REQUIRED=1 HISIM_WIRING_RULES_IMPLEMENTATIONS=rust HISIM_WIRING_RULES_GENERATED=3000
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_wiring_rules.py > /logs/gate_tests_rules.txt 2>&1
summary=$(tail -1 /logs/gate_tests_rules.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "tests/test_rust_wiring_rules.py: $summary (report: /logs/gate_tests_rules.txt)"
echo "GATE ok: tests/test_rust_wiring_rules.py ($summary)"
echo "GATE PASS"
