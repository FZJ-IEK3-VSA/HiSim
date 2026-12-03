#!/usr/bin/env bash
# The gate of the results_check task (bead 4fhq.37.10): Rust judges a run's results with the rules after the run as
# Python's judge_the_results does, the energy balance report and the port energies equal to Python's, every refusal
# Python's; the household's runs still write Python's all_kpis.json, and the KPI, wiring and executor harnesses stay
# Python's. Every check prints a line starting with GATE.
set -uo pipefail
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE '^rust/executor/' | grep -vE '^rust/simulator/(src/|Cargo\.toml$)' | grep -vE '^rust/postprocessing/' \
    | grep -vE '^rust/component/src/' | grep -vE '^rust/components/' | grep -vE '^rust/energy_system/src/' \
    | grep -vE '^rust/simulator/python/(src/lib\.rs|Cargo\.toml)$' | grep -vE '^rust/(Cargo\.toml|Cargo\.lock)$')
[ -z "$changed" ] || fail "the task changed files outside the paths the brief allows: $changed"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# Only a silenced limit the task adds counts: a file holding more of them than the committed one did.
silencing='allow(clippy::too_many_lines\|allow(clippy::too_many_arguments'
for file in $(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' | grep '\.rs$'); do
    now=$(grep -c "$silencing" "/workspace/$file" 2>/dev/null || true)
    before=$(git -C /workspace show "HEAD:$file" 2>/dev/null | grep -c "$silencing" || true)
    if [ "${now:-0}" -gt "${before:-0}" ]; then fail "a function silences a size limit in $file"; fi
done
echo "GATE ok: only the declarations, the components, the post-processing, the rules, the executor, the engine and its bindings changed, no unsafe, no silenced limits"

rm -rf /tmp/gate && mkdir -p /tmp/gate/rust && cp -r /workspace/rust/. /tmp/gate/rust/ || fail "cannot copy the crates"
cd /tmp/gate/rust || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
for crate in hisim-component hisim-wiring hisim-engine hisim-postprocessing hisim-executor; do
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "no producer manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: fmt, clippy -D warnings, cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
# Every module: the component KPI harness imports each component's own module, which builds on the post-processing crate.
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
python -c "import hisim_rust_engine as m; m.results_check_of_record" || fail "results_check_of_record does not import"
echo "GATE ok: wheels built, results_check_of_record imports"

cd "$WORKSPACE" || fail "no workspace"
suite() {  # $1: what, $2: the report, then the pytest arguments; every case passes, none skipped
    what=$1; report=$2; shift 2
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "$@" > "$report" 2>&1
    summary=$(tail -1 "$report")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" || fail "$what: $summary (report: $report)"
    echo "GATE ok: $what ($summary)"
}
HISIM_RESULTS_CHECK_REQUIRED=1 suite "the results are judged as Python judges them" /logs/gate_results_check.txt \
    tests/test_rust_results_check.py
HISIM_PURE_RUN_REQUIRED=1 suite "the household's runs still write Python's all_kpis.json" /logs/gate_record_kpis.txt \
    tests/test_rust_pure_run.py -k all_kpis
HISIM_ALL_KPIS_REQUIRED=1 suite "all_kpis.json from Python's inputs" /logs/gate_all_kpis.txt tests/rust_twins/test_all_kpis.py
HISIM_COST_KPIS_REQUIRED=1 HISIM_GENERAL_KPIS_REQUIRED=1 HISIM_TABLES_REQUIRED=1 suite "the cost, general and table parts" /logs/gate_parts.txt \
    tests/rust_twins/test_cost_kpis.py tests/rust_twins/test_general_kpis.py tests/rust_twins/test_opex_capex_tables.py
TWINS=weather,heating_curve,building,heat_pump,ems,utsp_connector,electricity_meter,hot_water_storage,dhw_storage,pv_system,battery,heat_distribution,heat_distribution_controller,heat_pump_controller_sh,heat_pump_controller_dhw
HISIM_KPIS_REQUIRED=$TWINS HISIM_KPIS_TWINS=$TWINS suite "every component's KPIs" /logs/gate_component_kpis.txt tests/rust_twins/test_kpis.py
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_executor.py > /logs/gate_executor.txt 2>&1
summary=$(tail -1 /logs/gate_executor.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the executor: $summary"
echo "GATE ok: the executor still plans and runs records as Python ($summary)"
HISIM_WIRING_REQUIRED=1 HISIM_WIRING_IMPLEMENTATIONS=rust suite "the wiring" /logs/gate_wiring.txt tests/test_rust_wiring.py
echo "GATE PASS"
