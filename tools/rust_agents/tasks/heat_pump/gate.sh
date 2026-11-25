#!/usr/bin/env bash
# The gate of the heat-pump task, run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only and /task/holdout. Exit 0 accepts the twin. Every check prints a line starting with GATE.
#
# What accepts a twin (D3, D7 of roadmap/rust_ideas/renovisor_rust_engine_spec.md): the build is clean; every case of
# the heat pump's harness agrees with Python, including the replay of the visible and the held-out traces; and
# full-year runs of the four heat-pump golden setups at 900 s and 60 s, in mixed mode on the twin, match their goldens.
set -uo pipefail

CRATE=/workspace/rust/hisim-heat-pump
BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/Cargo.toml" ] || fail "no crate at $CRATE"
ls /task/holdout/traces/*.jsonl.gz >/dev/null 2>&1 || fail "the held-out traces are not visible to the gate"

if grep -rnE '\bunsafe\b' /workspace/rust/*/src; then fail "a crate uses unsafe"; fi
# Any import of a Python module goes through one of these PyO3 calls; a plain string such as "hplib_parameters" is
# not an import.
if grep -rnE 'PyModule::import|\.import\(|import_bound|py\.import' /workspace/rust/*/src; then fail "a crate imports a Python module"; fi
echo "GATE ok: no unsafe, no Python imports"

# The crates are copied so the build can write; the heat pump may use the hydronics crate as a path dependency.
rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD/hisim-heat-pump" || fail "no crate"
export CARGO_TARGET_DIR=/tmp/gate-target
cargo clippy --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --quiet || fail "cargo test"
echo "GATE ok: cargo test"
maturin build --release --quiet --out /tmp/gate-wheels || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_heat_pump-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import hisim_rust_heat_pump" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd /workspace || fail "no workspace"
export HISIM_TWIN_REQUIRED=1
export HISIM_TWIN_IMPLEMENTATIONS=rust
harness() {  # the twin's cases of the harness, with the visible and the held-out traces; the full report to $1
    HISIM_TWIN_TRACES="/task/traces:/task/holdout/traces" python -m pytest -p no:cacheprovider -q -n 8 -rfE \
        tests/rust_twins/test_more_advanced_heat_pump.py > "$1" 2>&1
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

PAIRS=""
for setup in household_heatpump_building_sizer household_heatpump_car_building_sizer \
             household_heatpump_solar_thermal_building_sizer automatic_default_connections; do
    PAIRS="$PAIRS $setup:full_year_900s $setup:full_year_60s"
done
# shellcheck disable=SC2086
HISIM_TWINS=heat_pump python scripts/golden_check.py --pairs $PAIRS --jobs 8 --mode yaml --results-root /tmp/golden \
    2>&1 | tee /logs/gate_goldens.txt | tail -20
grep -q "GOLDEN CHECK OK" /logs/gate_goldens.txt || fail "the goldens in mixed mode"
attached=$(grep -l "runs its step on the Rust twin hisim_rust_heat_pump" /tmp/golden/golden-ref-check-yaml/_children/*.log | wc -l)
[ "$attached" -eq 8 ] || fail "the twin ran in only $attached of 8 golden runs"
echo "GATE ok: 8 full-year golden runs in mixed mode on the twin"
echo "GATE PASS"
