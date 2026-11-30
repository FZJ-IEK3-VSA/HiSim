#!/usr/bin/env bash
# The gate of the occupancy task (a whole component that reads prepared data, D18 and D19), run by run_agent.py in a
# fresh container that sees the agent's /workspace/rust read-only and /task/holdout. Exit 0 accepts the component. Every
# check prints a line starting with GATE.
#
# What accepts it (D3, D7 of roadmap/rust_ideas/renovisor_rust_engine_spec.md): the build is clean with and without the
# producer manifest; every case of the occupancy's harness agrees with Python, including the refusals of missing entries
# and the replay of the visible and the held-out traces in order (the shipped profile among them); hisim-cache, which the
# task may extend, still passes its key and reader harnesses; and full-year runs of four golden setups at 900 s and 60 s,
# in mixed mode on the component, match their goldens.
set -uo pipefail

CRATE=/workspace/rust/components/loadprofilegenerator_utsp_connector
BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/src/lib.rs" ] || fail "no source in $CRATE"
ls /task/holdout/traces/*.jsonl.gz >/dev/null 2>&1 || fail "the held-out traces are not visible to the gate"

if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes the component's two crates and hisim-cache, whose occupancy reader it may extend, and nothing else
# under rust/: the other shared crates (hisim-component, hisim-python-bridge), the other components, the engine and the workspace
# manifest are written by people and Opus.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/(components/loadprofilegenerator_utsp_connector|caching)/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the conversion changed files outside its two crates and hisim-cache: $changed"
# The size limits are not silenced (system_docs/rust_coding_style.md §5): too_many_lines nowhere, too_many_arguments
# only in the PyO3 crates, whose Python signature fixes the arguments.
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust --exclude-dir=python; then
    fail "a component silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the component's crates changed, size limits not silenced"
# A whole component reads only its interface (D18): nothing of the hand-over's attributes, state kinds or extra.
if grep -rnE '\.attributes\b|\.state_types\b|\.state_paths\b|\.extra\b|check_state_kinds|publishes_a_forecast' "$CRATE/src"; then
    fail "the component still reads Python's internals or the extra from the hand-over"
fi
if grep -rnE 'ConfigSizingError|SimulationWindowError|could not convert string to float|is not a usable|NameSyntax|AddressStep' "$CRATE/src"; then
    fail "the component carries the configuration reader's generic validation"
fi
# A run without Python reads Python's entries and writes none until it runs the generator itself (D19, bead 4fhq.65).
# Unit tests that write a temporary file keep to src/tests.rs.
if grep -rnE 'fs::write|File::create|OpenOptions|remove_file|fs::rename' "$CRATE/src" /workspace/rust/caching/src --exclude=tests.rs; then
    fail "the component writes or deletes in the cache"
fi
echo "GATE ok: the component reads only its configuration, its simulation parameters and its ports, and writes nothing"

# The crates are copied so the build can write.
rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
# A component cannot call into Python: no crate but the PyO3 ones has pyo3 among its dependencies.
for manifest in $(find . -name Cargo.toml -not -path ./Cargo.toml -not -path '*/python/*' -not -path ./python_bridge/Cargo.toml); do
    crate=$(sed -n 's/^name = "\(.*\)"$/\1/p' "$manifest" | head -1)
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
echo "GATE ok: only the PyO3 crates depend on pyo3"
unset HISIM_PRODUCER_MANIFEST
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy without the manifest"
echo "GATE ok: clippy -D warnings without the manifest"
# The manifest of this image's Python, which wrote the cache entries the component reads (D19).
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "cannot write the manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy with the manifest"
echo "GATE ok: clippy -D warnings with the manifest"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
for directory in components/loadprofilegenerator_utsp_connector caching; do
    (cd "$directory/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of $directory"
done
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_utsp_connector-*.whl \
    /tmp/gate-wheels/hisim_rust_cache-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import hisim_rust_utsp_connector, hisim_rust_cache" || fail "the modules do not import"
echo "GATE ok: wheel built and imported"

cd /workspace || fail "no workspace"
# The run's cache is the persistent volume the traces were recorded with: Python fills a missing entry there, and the
# component reads it there.
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
export HISIM_TWIN_REQUIRED=1
export HISIM_TWIN_IMPLEMENTATIONS=rust
harness() {  # the component's cases of the harness, with the visible and the held-out traces; the full report to $1
    HISIM_TWIN_TRACES="/task/traces:/task/holdout/traces" python -m pytest -p no:cacheprovider -q -n 8 -rfE \
        tests/rust_twins/test_utsp_connector.py > "$1" 2>&1
}
harness /logs/gate_harness.txt
summary=$(tail -1 /logs/gate_harness.txt)
# Errors in setup or collection with no failing case are retried once, and the retry is stated; a failing case never is.
if echo "$summary" | grep -q "error" && ! echo "$summary" | grep -q "failed"; then
    echo "GATE retry: the harness reported errors but no failure ($summary); its report is /logs/gate_harness.txt"
    harness /logs/gate_harness_retry.txt
    summary=$(tail -1 /logs/gate_harness_retry.txt)
fi
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "the harness, with the held-out traces: $summary"
echo "GATE ok: harness and trace replays ($summary)"

# hisim-cache still gives Python's keys and reads Python's entries. Their cases build setups, so they run in a writable
# copy of the checkout, as the cache tasks' gates run them.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
run_tests() {  # $1 the test file, $2 the report
    (cd "$WORKSPACE" && PYTHONPATH="/tmp/gate-site:$WORKSPACE" python -m pytest -p no:cacheprovider -q -n 8 -rfE "$1" > "$2" 2>&1)
    summary=$(tail -1 "$2")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
        || fail "$1: $summary (report: $2)"
    echo "GATE ok: $1 ($summary)"
}
HISIM_CACHE_KEYS_REQUIRED=1 HISIM_CACHE_KEYS_IMPLEMENTATIONS=rust run_tests tests/test_rust_cache_keys.py /logs/gate_keys.txt
HISIM_CACHE_READERS_REQUIRED=1 HISIM_CACHE_READERS_IMPLEMENTATIONS=rust run_tests tests/test_rust_cache_readers.py /logs/gate_readers.txt

PAIRS=""
for setup in household_heatpump_building_sizer household_gas_building_sizer dynamic_components basic_household; do
    PAIRS="$PAIRS $setup:full_year_900s $setup:full_year_60s"
done
# shellcheck disable=SC2086
HISIM_TWINS=utsp_connector python scripts/golden_check.py --pairs $PAIRS --jobs 8 --mode yaml --results-root /tmp/golden \
    2>&1 | tee /logs/gate_goldens.txt | tail -20
grep -q "GOLDEN CHECK OK" /logs/gate_goldens.txt || fail "the goldens in mixed mode"
attached=$(grep -l "runs its step on the Rust twin hisim_rust_utsp_connector" /tmp/golden/golden-ref-check-yaml/_children/*.log | wc -l)
[ "$attached" -eq 8 ] || fail "the component ran in only $attached of 8 golden runs"
echo "GATE ok: 8 full-year golden runs in mixed mode on the component"
echo "GATE PASS"
