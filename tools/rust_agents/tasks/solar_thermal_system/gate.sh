#!/usr/bin/env bash
# The gate of the solar thermal system task (a whole component, D18), run by run_agent.py in a fresh container
# that sees the agent's /workspace/rust read-only and /task/holdout. Exit 0 accepts the twin. Every check prints a line
# starting with GATE.
#
# What accepts a twin (D3, D7 of roadmap/rust_ideas/renovisor_rust_engine_spec.md): the build is clean; every case of
# the solar thermal system's collector circuit's harness agrees with Python, including the replay of the visible and the held-out traces; and full-year
# runs of the three setups with a solar thermal system (the gas and the heat-pump building sizers, the gas household)
# at 900 s and 60 s, in mixed mode on the twin, match their goldens.
set -uo pipefail

TWIN=solar_thermal_system
CRATE_NAME=hisim-solar-thermal-system
MODULE=hisim_rust_solar_thermal_system
CRATE_DIRECTORY=components/solar_thermal_system/solar_thermal_system
CRATE=/workspace/rust/$CRATE_DIRECTORY
BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/Cargo.toml" ] || fail "no crate at $CRATE"
ls /task/holdout/traces/*.jsonl.gz >/dev/null 2>&1 || fail "the held-out traces are not visible to the gate"

if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes the twin's two crates and nothing else under rust/: the shared crates (hisim-component, hisim-python-bridge,
# hisim-hydronics, hisim-cache), the other twins and the workspace files are written by people and Opus, never by a
# conversion.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE "^rust/$CRATE_DIRECTORY/" | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside the twin's two crates: $changed"
# The size limits are not silenced (system_docs/rust_coding_style.md §5): too_many_lines nowhere, too_many_arguments
# only in the PyO3 crates, whose Python signature fixes the arguments.
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust --exclude-dir=python; then
    fail "a twin silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the twin's crates changed, size limits not silenced"
# A whole component reads only its interface (D18): nothing of the hand-over's attributes, state kinds or extra.
if grep -rnE '\.attributes\b|\.state_types\b|\.state_paths\b|\.extra\b|check_state_kinds' "$CRATE/src"; then
    fail "the component still reads Python's internals from the hand-over"
fi
# The reader's generic validation is not the component's: the identity's names, unresolved sized fields, Python's
# float() of a string, the simulation window, the configuration's own __post_init__ checks.
if grep -rnE 'ConfigSizingError|SimulationWindowError|could not convert string to float|is not a usable|NameSyntax|AddressStep|pump_target_lift_in_kelvin must be|pump_minimum_mass_flow_in_kg_per_hour_per_m2 must be|pump_maximum_mass_flow_in_kg_per_hour_per_m2 must be' "$CRATE/src"; then
    fail "the component carries the configuration reader's generic validation"
fi
# A twin crate depends on the shared crates only, not on another twin's crate.
for dependency in $(grep -oE '^hisim-[a-z-]+' "$CRATE/Cargo.toml" | sort -u); do
    case "$dependency" in
        hisim-component|hisim-hydronics|"$CRATE_NAME") ;;
        *) fail "$CRATE_NAME depends on $dependency: only hisim-component and hisim-hydronics are shared" ;;
    esac
done
echo "GATE ok: the component reads only its configuration, its simulation parameters and its ports"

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
# Crates that key cache entries test their keys against this image's Python's producer manifest (D19).
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "cannot write the manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: clippy -D warnings"
cargo test --workspace --quiet || fail "cargo test"
echo "GATE ok: cargo test"
(cd "$CRATE_DIRECTORY/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/${MODULE}-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import $MODULE" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd /workspace || fail "no workspace"
export HISIM_TWIN_REQUIRED=1
export HISIM_TWIN_IMPLEMENTATIONS=rust
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
harness() {  # the twin's cases of the harness, with the visible and the held-out traces; the full report to $1
    HISIM_TWIN_TRACES="/task/traces:/task/holdout/traces" python -m pytest -p no:cacheprovider -q -n 8 -rfE \
        "tests/rust_twins/test_${TWIN}.py" > "$1" 2>&1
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
for setup in household_gas_solar_thermal_building_sizer household_heatpump_solar_thermal_building_sizer household_gas_solar_thermal; do
    PAIRS="$PAIRS $setup:full_year_900s $setup:full_year_60s"
done
# shellcheck disable=SC2086
HISIM_TWINS=$TWIN python scripts/golden_check.py --pairs $PAIRS --jobs 6 --mode yaml --results-root /tmp/golden \
    2>&1 | tee /logs/gate_goldens.txt | tail -20
grep -q "GOLDEN CHECK OK" /logs/gate_goldens.txt || fail "the goldens in mixed mode"
attached=$(grep -l "runs its step on the Rust twin $MODULE\b" /tmp/golden/golden-ref-check-yaml/_children/*.log | wc -l)
[ "$attached" -eq 6 ] || fail "the twin ran in only $attached of 6 golden runs"
echo "GATE ok: 6 full-year golden runs in mixed mode on the twin"
echo "GATE PASS"
