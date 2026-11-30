#!/usr/bin/env bash
# The gate of the cache_keys task (D19, bead 4fhq.60), run by run_agent.py in a fresh container that sees the agent's
# /workspace/rust read-only. Exit 0 accepts the crate. Every check prints a line starting with GATE.
#
# What accepts the cache keys: only the crate and its Python module changed; the build is clean with and without the
# producer manifest; every case of tests/test_rust_cache_keys.py on the Rust module, none skipped (every producer key
# and occupancy key every golden setup at 900 s and 60 s looks up, generated values, refusals, the embedded manifest);
# and the cache readers of the same crate still pass.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "/workspace/rust/hisim-cache/src/lib.rs" ] || fail "no source in rust/hisim-cache"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes its crate and its Python module and nothing else under rust/: the shared crates, the other crates and
# the workspace manifest are written by people and Opus.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/(hisim-cache|python/hisim-rust-cache)/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its crate and its Python module: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust/hisim-cache; then
    fail "the crate silences the 6-argument limit instead of passing a struct"
fi
if grep -rn 'preserve_order' /workspace/rust --include=Cargo.toml; then fail "a crate enables serde_json's preserve_order"; fi
echo "GATE ok: no unsafe, only the crate and its module changed, size limits not silenced, no preserve_order"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
if cargo tree --quiet -p hisim-cache -e normal | grep -q pyo3; then fail "hisim-cache depends on pyo3"; fi
echo "GATE ok: hisim-cache does not depend on pyo3"
unset HISIM_PRODUCER_MANIFEST
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy without the manifest"
echo "GATE ok: clippy -D warnings without the manifest"
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "cannot write the manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy with the manifest"
echo "GATE ok: clippy -D warnings with the manifest"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
(cd python/hisim-rust-cache && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_cache-*.whl || fail "wheel install"
# The golden cases build setups, and a build needs a writable cache directory: the tests run in a writable copy whose
# default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_cache" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd "$WORKSPACE" || fail "no workspace"
run_tests() {  # $1 the test file, $2 the report; the variables select the Rust module and require it
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "$1" > "$2" 2>&1
    summary=$(tail -1 "$2")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
        || fail "$1: $summary (report: $2)"
    echo "GATE ok: $1 ($summary)"
}
HISIM_CACHE_KEYS_REQUIRED=1 HISIM_CACHE_KEYS_IMPLEMENTATIONS=rust run_tests tests/test_rust_cache_keys.py /logs/gate_keys.txt
HISIM_CACHE_READERS_REQUIRED=1 HISIM_CACHE_READERS_IMPLEMENTATIONS=rust run_tests tests/test_rust_cache_readers.py /logs/gate_readers.txt
echo "GATE PASS"
