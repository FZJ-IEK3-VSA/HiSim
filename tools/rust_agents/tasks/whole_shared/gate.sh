#!/usr/bin/env bash
# The gate of the shared-construction task (D18, bead 4fhq.33.9), run by run_agent.py in a fresh container that sees
# the agent's /workspace/rust read-only and /task/holdout. Exit 0 accepts the change. Every check prints a line starting
# with GATE.
#
# What accepts it: only the shared crate, the eight whole components (and their PyO3 crates) and the lock file changed;
# the build is clean; none of the eight reads the hand-over's internals or still carries the reader's generic
# validation; every case of the eight harnesses agrees with Python, including the replay of the visible and the
# held-out traces; and full-year runs of eleven golden setups at 900 s and 60 s, with all eight in mixed mode at once,
# match their goldens, each component on its Rust twin in at least one of them.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }
COMPONENTS="heating_curve heat_distribution heat_pump_controller_dhw dhw_storage heat_distribution_controller \
heat_pump_controller_sh hot_water_storage battery"
CRATES=""
for component in $COMPONENTS; do
    case $component in
        heat_pump_controller_dhw) dashed=heat-pump-controller-dhw ;;
        heat_pump_controller_sh) dashed=heat-pump-controller-sh ;;
        *) dashed=${component//_/-} ;;
    esac
    CRATES="$CRATES $dashed"
done
# Where each crate lies, below rust/: the mirror of its Python module (system_docs/rust_coding_style.md §1).
declare -A DIRECTORY=(
    [heating-curve]=components/heating_curve
    [heat-distribution]=components/heat_distribution_system/heat_distribution
    [heat-pump-controller-dhw]=components/more_advanced_heat_pump/controller_dhw
    [dhw-storage]=components/simple_water_storage/simple_dhw_storage
    [heat-distribution-controller]=components/heat_distribution_system/heat_distribution_controller
    [heat-pump-controller-sh]=components/more_advanced_heat_pump/controller_space_heating
    [hot-water-storage]=components/simple_water_storage/simple_hot_water_storage
    [battery]=components/advanced_battery_bslib
)

ls /task/holdout/traces/*.jsonl.gz >/dev/null 2>&1 || fail "the held-out traces are not visible to the gate"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
allowed="component"
for dashed in $CRATES; do allowed="$allowed|${DIRECTORY[$dashed]}"; done
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE "^rust/($allowed)/" | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the change touched files outside the shared crate and the eight components: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust --exclude-dir=python; then
    fail "a crate silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the shared crate and the eight components changed, size limits not silenced"

for dashed in $CRATES; do
    src=/workspace/rust/${DIRECTORY[$dashed]}/src
    if grep -rnE '\.attributes\b|\.state_types\b|\.state_paths\b|\.extra\b|check_state_kinds' "$src"; then
        fail "hisim-$dashed reads Python's internals from the hand-over"
    fi
    # The reader's generic validation (step 1 of the brief): the identity's names, unresolved sized fields, Python's
    # float() of a string, the simulation window.
    if grep -rnE 'ConfigSizingError|SimulationWindowError|could not convert string to float|is not a usable|NameSyntax|AddressStep' "$src"; then
        fail "hisim-$dashed still carries the reader's generic validation"
    fi
done
echo "GATE ok: the eight read only their interface and carry none of the reader's validation"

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
cargo test --workspace --quiet || fail "cargo test"
echo "GATE ok: cargo test"
for dashed in $CRATES; do
    (cd "${DIRECTORY[$dashed]}/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of $dashed"
done
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
for dashed in $CRATES; do
    python -c "import hisim_rust_${dashed//-/_}" || fail "hisim_rust_${dashed//-/_} does not import"
done
echo "GATE ok: eight wheels built and imported"

cd /workspace || fail "no workspace"
export HISIM_TWIN_REQUIRED=1
export HISIM_TWIN_IMPLEMENTATIONS=rust
TESTS=""
for component in $COMPONENTS; do TESTS="$TESTS tests/rust_twins/test_$component.py"; done
harness() {  # the eight harnesses, with the visible and the held-out traces; the full report to $1
    # shellcheck disable=SC2086
    HISIM_TWIN_TRACES="/task/traces:/task/holdout/traces" python -m pytest -p no:cacheprovider -q -n 8 -rfE $TESTS \
        > "$1" 2>&1
}
harness /logs/gate_harness.txt
summary=$(tail -1 /logs/gate_harness.txt)
if echo "$summary" | grep -q "error" && ! echo "$summary" | grep -q "failed"; then
    echo "GATE retry: the harness reported errors but no failure ($summary); its report is /logs/gate_harness.txt"
    harness /logs/gate_harness_retry.txt
    summary=$(tail -1 /logs/gate_harness_retry.txt)
fi
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "the harnesses, with the held-out traces: $summary"
echo "GATE ok: eight harnesses and trace replays ($summary)"

PAIRS=""
for setup in household_heatpump_building_sizer household_gas_building_sizer household_electric_heating_building_sizer \
    basic_household_only_heating household_district_heating_building_sizer gas_boiler_household \
    household_heatpump_car_building_sizer household_heatpump_solar_thermal_building_sizer automatic_default_connections \
    household_gas_solar_thermal_building_sizer dynamic_components; do
    PAIRS="$PAIRS $setup:full_year_900s $setup:full_year_60s"
done
TWINS=$(echo $COMPONENTS | tr ' ' ',')
# shellcheck disable=SC2086
HISIM_TWINS=$TWINS python scripts/golden_check.py --pairs $PAIRS --jobs 8 --mode yaml --results-root /tmp/golden \
    2>&1 | tee /logs/gate_goldens.txt | tail -20
grep -q "GOLDEN CHECK OK" /logs/gate_goldens.txt || fail "the goldens in mixed mode"
for dashed in $CRATES; do
    module=hisim_rust_${dashed//-/_}
    attached=$(grep -l "runs its step on the Rust twin $module" /tmp/golden/golden-ref-check-yaml/_children/*.log | wc -l)
    [ "$attached" -ge 1 ] || fail "$module ran in none of the golden runs"
    echo "GATE ok: $module ran in $attached golden runs"
done
echo "GATE ok: 22 full-year golden runs in mixed mode with all eight components on"
echo "GATE PASS"
