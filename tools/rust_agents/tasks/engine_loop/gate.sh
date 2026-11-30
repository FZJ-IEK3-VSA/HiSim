#!/usr/bin/env bash
# The gate of the engine-loop task, run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only. Exit 0 accepts the loop. Every check prints a line starting with GATE.
#
# What accepts the loop (acceptance 2 and 3 of roadmap/rust_ideas/renovisor_rust_engine_spec.md §4.7): the build is
# clean; the protocol agrees with the Python stand-in call by call on ten times the visible number of generated plans;
# real energy systems over a winter day give the Python loop's results bit for bit; the full-year 900 s goldens of all
# 23 golden setups match on the loop with every component called back; and the heat-pump setups' full-year goldens
# match with the heat pump running natively in the loop.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

for crate in hisim-engine simulator/python; do
    [ -f "/workspace/rust/$crate/src/lib.rs" ] || fail "no source in rust/$crate"
done
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes two crates and nothing else under rust/.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/simulator/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its two crates: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust/simulator; then
    fail "the engine silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the two crates changed, size limits not silenced"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
for manifest in $(find . -name Cargo.toml -not -path ./Cargo.toml -not -path '*/python/*' -not -path ./python_bridge/Cargo.toml); do
    crate=$(sed -n 's/^name = "\(.*\)"$/\1/p' "$manifest" | head -1)
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
echo "GATE ok: only the PyO3 crates depend on pyo3"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
for directory in simulator components/more_advanced_heat_pump/heat_pump; do
    (cd "$directory/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of $directory"
done
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import hisim_rust_engine, hisim_rust_heat_pump" || fail "the modules do not import"
echo "GATE ok: wheels built and imported"

cd /workspace || fail "no workspace"
export HISIM_ENGINE_REQUIRED=1 HISIM_ENGINE_IMPLEMENTATIONS=rust HISIM_ENGINE_TOY_PLANS=400
python -m pytest -p no:cacheprovider -q -n 8 -rfE -m "base or extendedbase" tests/test_rust_loop.py > /logs/gate_tests.txt 2>&1
summary=$(tail -1 /logs/gate_tests.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "tests/test_rust_loop.py: $summary (report: /logs/gate_tests.txt)"
echo "GATE ok: protocol and winter days ($summary)"

PAIRS=$(python -c "
import json
config = json.load(open('scripts/golden_config.json'))
print(' '.join(s['id'] + ':full_year_900s' for s in config['setups'] if 'full_year_900s' in (s.get('seconds') or {})))")
count=$(echo "$PAIRS" | wc -w)
# shellcheck disable=SC2086
HISIM_ENGINE=rust python scripts/golden_check.py --pairs $PAIRS --jobs 8 --mode yaml --results-root /tmp/golden \
    > /logs/gate_goldens.txt 2>&1
tail -5 /logs/gate_goldens.txt
grep -q "GOLDEN CHECK OK" /logs/gate_goldens.txt || fail "the goldens on the loop (report: /logs/gate_goldens.txt)"
ran=$(grep -l "runs on the engine hisim_rust_engine" /tmp/golden/golden-ref-check-yaml/_children/*.log | wc -l)
[ "$ran" -eq "$count" ] || fail "the loop ran $ran of $count golden runs"
echo "GATE ok: $count full-year 900 s goldens on the loop, every component called back"

NATIVE=""
for setup in household_heatpump_building_sizer household_heatpump_car_building_sizer household_heatpump_solar_thermal_building_sizer; do
    NATIVE="$NATIVE $setup:full_year_900s"
done
NATIVE="$NATIVE household_heatpump_building_sizer:full_year_60s"
# shellcheck disable=SC2086
HISIM_ENGINE=rust HISIM_TWINS=heat_pump python scripts/golden_check.py --pairs $NATIVE --jobs 4 --mode yaml \
    --results-root /tmp/golden_native > /logs/gate_goldens_native.txt 2>&1
tail -5 /logs/gate_goldens_native.txt
grep -q "GOLDEN CHECK OK" /logs/gate_goldens_native.txt || fail "the goldens with the heat pump native (report: /logs/gate_goldens_native.txt)"
native=$(grep -l "natively \['" /tmp/golden_native/golden-ref-check-yaml/_children/*.log | wc -l)
[ "$native" -eq 4 ] || fail "the heat pump ran natively in only $native of 4 golden runs"
echo "GATE ok: 4 heat-pump goldens with the heat pump native in the loop"
grep -h "Simulation took" /tmp/golden/golden-ref-check-yaml/_children/household_heatpump_building_sizer__full_year_900s.log \
    /tmp/golden_native/golden-ref-check-yaml/_children/household_heatpump_building_sizer__full_year_900s.log 2>/dev/null \
    | sed 's/^/GATE info: /'
echo "GATE PASS"
