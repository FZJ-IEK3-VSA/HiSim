#!/usr/bin/env bash
# The gate of the occupancy_reader task, run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only. Exit 0 accepts the crate. Every check prints a line starting with GATE.
#
# What accepts the reader of the occupancy's cache entries (roadmap/rust_ideas/renovisor_rust_engine_spec.md §4.8,
# bead 4fhq.52): the build is clean and every case of tests/test_rust_cache_readers.py on the Rust crate, none skipped:
# minute profiles written as the occupancy writes them, across both daylight-saving switches and at several steps,
# summed over households and entries, the refusals, the occupancy files of every golden setup at 900 s and 60 s read
# bit for bit into what its component holds, and the weather, PV and solar-gain readers the crate already has.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "/workspace/rust/hisim-cache/src/lib.rs" ] || fail "no source in rust/hisim-cache"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes one crate and nothing else under rust/: its PyO3 module, the shared crates and the workspace
# manifest are written by people and Opus.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/hisim-cache/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its crate: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust/hisim-cache; then
    fail "the crate silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the crate changed, size limits not silenced"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
if cargo tree --quiet -p hisim-cache -e normal | grep -q pyo3; then fail "hisim-cache depends on pyo3"; fi
echo "GATE ok: hisim-cache does not depend on pyo3"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
(cd python/hisim-rust-cache && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_cache-*.whl || fail "wheel install"
# The golden cases build setups, and a build needs a writable cache directory: the suite clears HISIM_CACHE_*
# (tests/conftest.py), so a build uses the default hisim/inputs/cache, which the read-only checkout cannot hold. The
# tests run in a writable copy whose default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_cache" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd "$WORKSPACE" || fail "no workspace"
export HISIM_CACHE_READERS_REQUIRED=1 HISIM_CACHE_READERS_IMPLEMENTATIONS=rust
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_cache_readers.py > /logs/gate_tests.txt 2>&1
summary=$(tail -1 /logs/gate_tests.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "tests/test_rust_cache_readers.py: $summary (report: /logs/gate_tests.txt)"
echo "GATE ok: tests/test_rust_cache_readers.py ($summary)"
echo "GATE PASS"
