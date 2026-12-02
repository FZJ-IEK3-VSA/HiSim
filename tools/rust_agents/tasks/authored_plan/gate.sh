#!/usr/bin/env bash
# The gate of the authored_plan task (bead 4fhq.38): an authored energy-system file is configured, sized and planned in
# Rust alone, and the plan equals Python's plan of the same setup for every setup the Rust sizing covers, at 900 s and
# 60 s; configuring, sizing, the record reader, the wiring and the executor stay Python's. Every check prints a line
# starting with GATE.
set -uo pipefail
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE '^rust/executor/' | grep -vE '^rust/energy_system/src/' | grep -vE '^rust/config/src/' \
    | grep -vE '^rust/simulator/python/(src/lib\.rs|Cargo\.toml)$' | grep -vE '^rust/(Cargo\.toml|Cargo\.lock)$')
[ -z "$changed" ] || fail "the task changed files outside the paths the brief allows: $changed"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_lines\|allow(clippy::too_many_arguments' /workspace/rust/executor /workspace/rust/config /workspace/rust/energy_system; then
    fail "a function silences a size limit"
fi
echo "GATE ok: only the executor, the reader, the sizing kernel and the engine's bindings changed, no unsafe, no silenced limits"

rm -rf /tmp/gate && mkdir -p /tmp/gate/rust && cp -r /workspace/rust/. /tmp/gate/rust/ || fail "cannot copy the crates"
cd /tmp/gate/rust || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
for crate in hisim-wiring hisim-config hisim-executor; do
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "no producer manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: fmt, clippy -D warnings, cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
(cd energy_system/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of the reader"
(cd simulator/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of the engine"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
# The cases build setups, and a build needs a writable cache directory: the suite clears HISIM_CACHE_* (tests/conftest.py),
# so the tests run in a writable copy whose default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && rm -rf "$WORKSPACE/hisim/inputs/cache" && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_engine as m; m.plan_of_authored" || fail "plan_of_authored does not import"
echo "GATE ok: wheels built, plan_of_authored imports"

cd "$WORKSPACE" || fail "no workspace"
suite() {  # $1: what, $2: the report, then the pytest arguments; every case passes, none skipped
    what=$1; report=$2; shift 2
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "$@" > "$report" 2>&1
    summary=$(tail -1 "$report")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" || fail "$what: $summary (report: $report)"
    echo "GATE ok: $what ($summary)"
}
HISIM_PURE_RUN_REQUIRED=1 HISIM_EXECUTOR_REQUIRED=1 suite "the plan of every authored file is Python's" /logs/gate_authored_plan.txt \
    tests/test_rust_pure_run.py -k plan_of_an_authored
HISIM_CONFIGURED_REQUIRED=1 suite "configuring is still Python's" /logs/gate_configured.txt tests/rust_twins/test_configured_system.py
HISIM_SIZED_REQUIRED=1 suite "sizing is still Python's" /logs/gate_sized.txt tests/rust_twins/test_sized_system.py
HISIM_REALIZED_RECORD_REQUIRED=1 HISIM_REALIZED_RECORD_IMPLEMENTATIONS=rust suite "the record reader" /logs/gate_realized_record.txt tests/test_rust_realized_record.py
HISIM_WIRING_REQUIRED=1 HISIM_WIRING_IMPLEMENTATIONS=rust suite "the wiring" /logs/gate_wiring.txt tests/test_rust_wiring.py
HISIM_WIRING_PLAN_REQUIRED=1 HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust suite "the wiring plan" /logs/gate_wiring_plan.txt tests/test_rust_wiring_plan.py
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_executor.py > /logs/gate_executor.txt 2>&1
summary=$(tail -1 /logs/gate_executor.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the executor: $summary"
echo "GATE ok: the executor still plans and runs records as Python ($summary)"
echo "GATE PASS"
