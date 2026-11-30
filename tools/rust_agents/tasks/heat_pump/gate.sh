#!/usr/bin/env bash
# The gate of the heat-pump task (a whole component, D18), run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only and /task/holdout. Exit 0 accepts the twin. Every check prints a line starting with GATE.
#
# What accepts a twin (D3, D7 of roadmap/rust_ideas/renovisor_rust_engine_spec.md): the build is clean; every case of
# the heat pump's harness agrees with Python, including the replay of the visible and the held-out traces; and
# full-year runs of the four heat-pump golden setups at 900 s and 60 s, in mixed mode on the twin, match their goldens.
set -uo pipefail

CRATE=/workspace/rust/components/more_advanced_heat_pump/heat_pump
BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/Cargo.toml" ] || fail "no crate at $CRATE"
ls /task/holdout/traces/*.jsonl.gz >/dev/null 2>&1 || fail "the held-out traces are not visible to the gate"

if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The shared crates and the workspace manifest are written by people and Opus, never by a conversion.
git -C /workspace diff --quiet HEAD -- rust/component rust/python_bridge rust/Cargo.toml rust/clippy.toml rust/rustfmt.toml \
    || fail "the conversion changed a shared crate or a workspace file"
# The size limits are not silenced (system_docs/rust_coding_style.md §5): too_many_lines nowhere, too_many_arguments
# only in the PyO3 crates, whose Python signature fixes the arguments.
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust --exclude-dir=python; then
    fail "a twin silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, shared crates unchanged, size limits not silenced"
# A whole component reads only its interface (D18): nothing of the hand-over's attributes, state kinds or extra.
if grep -rnE '\.attributes\b|\.state_types\b|\.state_paths\b|\.extra\b|check_state_kinds' "$CRATE/src"; then
    fail "the component still reads Python's internals from the hand-over"
fi
echo "GATE ok: the component reads only its configuration, its simulation parameters and its ports"
# The crate carries hplib's database and the recorded answers of get_parameters: both copies must be the originals.
HPLIB_DIR="$(python -c 'import hplib, os; print(os.path.dirname(hplib.__file__))')" || fail "cannot locate hplib"
[ "$(python -c 'from importlib import metadata; print(metadata.version("hplib"))')" = "1.9" ] \
    || fail "the installed hplib is not 1.9, the release the crate mirrors"
cmp -s "$HPLIB_DIR/hplib_database.csv" "$CRATE/data/hplib_database.csv" \
    || fail "rust/components/more_advanced_heat_pump/heat_pump/data/hplib_database.csv is not hplib 1.9's hplib_database.csv"
cmp -s /task/hplib_cases.json "$CRATE/tests/data/hplib_cases.json" \
    || fail "rust/components/more_advanced_heat_pump/heat_pump/tests/data/hplib_cases.json is not the task's hplib_cases.json"
echo "GATE ok: the crate's hplib database is hplib 1.9's and its get_parameters cases are the recorded ones"

# The crates are copied so the build can write.
rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
# A twin cannot call into Python: no crate but the PyO3 ones has pyo3 among its dependencies.
for manifest in $(find . -name Cargo.toml -not -path ./Cargo.toml -not -path '*/python/*' -not -path ./python_bridge/Cargo.toml); do
    crate=$(sed -n 's/^name = "\(.*\)"$/\1/p' "$manifest" | head -1)
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
echo "GATE ok: only the PyO3 crates depend on pyo3"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test --quiet -p hisim-heat-pump --test hplib_get_parameters >/tmp/gate-hplib.txt 2>&1 \
    || { tail -20 /tmp/gate-hplib.txt; fail "hplib's get_parameters is not reproduced bit for bit (tests/hplib_get_parameters.rs)"; }
echo "GATE ok: get_parameters reproduced bit for bit: every recorded generic fit, refusal and named model"
echo "GATE ok: clippy -D warnings"
cargo test --workspace --quiet || fail "cargo test"
echo "GATE ok: cargo test"
(cd components/more_advanced_heat_pump/heat_pump/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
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
