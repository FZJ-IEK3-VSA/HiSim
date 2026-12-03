#!/usr/bin/env bash
# The gate of the expanded_system task (bead 4fhq.36.1): Rust reads and expands an authored file's groups and variants
# as Python does, for every shipped file, every switch of it and every document the group and variant tests read; the
# grouped heat-pump twin plans and records as Python's; configuring, sizing, the records, the wiring, the executor and
# the whole run stay Python's. Every check prints a line starting with GATE.
set -uo pipefail
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE '^rust/executor/' | grep -vE '^rust/energy_system/src/' | grep -vE '^rust/config/src/' \
    | grep -vE '^rust/simulator/python/(src/lib\.rs|Cargo\.toml)$' | grep -vE '^rust/(Cargo\.toml|Cargo\.lock)$')
[ -z "$changed" ] || fail "the task changed files outside the paths the brief allows: $changed"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# Only an allow the task adds counts: one already committed is not the task's.
for file in $(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' | grep '\.rs$'); do
    now=$(grep -c 'allow(clippy::too_many_lines\|allow(clippy::too_many_arguments' "/workspace/$file" || true)
    before=$(git -C /workspace show "HEAD:$file" 2>/dev/null | grep -c 'allow(clippy::too_many_lines\|allow(clippy::too_many_arguments' || true)
    [ "${now:-0}" -le "${before:-0}" ] || fail "a function in $file silences a size limit"
done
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
for module in $(find . -name pyproject.toml -path "*python*" -not -path "./target/*" | sed 's|/pyproject.toml||'); do
    (cd "$module" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of $module"
done
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
# The cases build setups, and a build needs a writable cache directory: the suite clears HISIM_CACHE_* (tests/conftest.py),
# so the tests run in a writable copy whose default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && rm -rf "$WORKSPACE/hisim/inputs/cache" && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_engine as m; m.expanded_energy_system; m.realized_record_text" || fail "the expansion does not import"
echo "GATE ok: wheels built, the expansion imports"

cd "$WORKSPACE" || fail "no workspace"
suite() {  # $1: what, $2: the report, then the pytest arguments; every case passes, none skipped
    what=$1; report=$2; shift 2
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "$@" > "$report" 2>&1
    summary=$(tail -1 "$report")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" || fail "$what: $summary (report: $report)"
    echo "GATE ok: $what ($summary)"
}
HISIM_EXPANDED_REQUIRED=1 suite "every document expands or is refused as Python's" /logs/gate_expanded.txt \
    tests/rust_twins/test_expanded_system.py
HISIM_PURE_RUN_REQUIRED=1 suite "the authored files plan as Python's, the grouped twin with them" /logs/gate_plans.txt \
    tests/test_rust_pure_run.py -k plan_of_an_authored
HISIM_REALIZED_RECORDS_REQUIRED=1 suite "both records are Python's, byte for byte, the grouped twin's with them" \
    /logs/gate_realized_records.txt tests/rust_twins/test_realized_records.py
HISIM_CONFIGURED_REQUIRED=1 suite "configuring is still Python's" /logs/gate_configured.txt tests/rust_twins/test_configured_system.py
HISIM_SIZED_REQUIRED=1 suite "sizing is still Python's" /logs/gate_sized.txt tests/rust_twins/test_sized_system.py
HISIM_REALIZED_RECORD_REQUIRED=1 HISIM_REALIZED_RECORD_IMPLEMENTATIONS=rust suite "the record reader" /logs/gate_realized_record.txt tests/test_rust_realized_record.py
HISIM_WIRING_REQUIRED=1 HISIM_WIRING_IMPLEMENTATIONS=rust suite "the wiring" /logs/gate_wiring.txt tests/test_rust_wiring.py
HISIM_WIRING_PLAN_REQUIRED=1 HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust suite "the wiring plan" /logs/gate_wiring_plan.txt tests/test_rust_wiring_plan.py
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_executor.py > /logs/gate_executor.txt 2>&1
summary=$(tail -1 /logs/gate_executor.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the executor: $summary"
echo "GATE ok: the executor still plans and runs records as Python ($summary)"
HISIM_PURE_RUN_REQUIRED=1 suite "the household's runs still write Python's all_kpis.json" /logs/gate_all_kpis.txt \
    tests/test_rust_pure_run.py -k all_kpis
echo "GATE PASS"
