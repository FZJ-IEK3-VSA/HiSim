#!/usr/bin/env bash
# The gate of the sizing task, run by run_agent.py in a fresh container that sees the agent's /workspace/rust
# read-only. Exit 0 accepts the crates. Every check prints a line starting with GATE.
#
# What accepts sizing (roadmap/rust_ideas/renovisor_rust_engine_spec.md §4.10, beads 4fhq.36.3 and .36.4): the build is
# clean, every case of tests/rust_twins/test_sized_system.py passes on the engine module, none skipped (the heat-pump
# household's and automatic_default_connections' sized configurations and lookups equal to Python's), the reading of
# realized records and the wiring harnesses still pass, and the executor still plans and runs the household as Python.
set -uo pipefail

BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "/workspace/rust/config/src/engine.rs" ] || fail "no engine.rs in rust/config"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes the new crate rust/config, the sizing code of the heat-pump household's classes in their crates, the
# engine's registry and module, and the workspace's member list; not the generated config manifest, not the reader.
COMPONENTS='building|generic_pv_system|heating_curve|weather|loadprofilegenerator_utsp_connector|simple_water_storage/simple_hot_water_storage|heat_distribution_system/heat_distribution_controller|more_advanced_heat_pump/heat_pump'
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/config/' | grep -vE "^rust/components/($COMPONENTS)/(src/|Cargo\.toml$)" \
    | grep -vE '^rust/simulator/(src/native\.rs|Cargo\.toml|python/src/lib\.rs|python/Cargo\.toml)$' \
    | grep -vE '^rust/(Cargo\.toml|Cargo\.lock)$')
[ -z "$changed" ] || fail "the task changed files outside the crate's source: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust/config; then
    fail "the crate silences the 6-argument limit instead of passing a struct"
fi
echo "GATE ok: no unsafe, only the crate's source changed, size limits not silenced"
# The reader takes what it knows of the configuration classes from the manifest, not from a table of its own.
# Test code is exempt: tests.rs, and everything from a file's #[cfg(test)] on.
hard_coded=$(find /workspace/rust/config/src -name '*.rs' ! -name tests.rs | while read -r file; do
    sed '/#\[cfg(test)\]/,$d' "$file" | grep -nE '"(GenericBoiler|Weather|Building|GasMeter)Config"|"Gas" *=>|"GAS" *=>' | sed "s|^|$file:|"
done)
if [ -n "$hard_coded" ]; then
    echo "$hard_coded"
    fail "the sizing kernel hard-codes a configuration class's knowledge instead of reading the manifest"
fi
echo "GATE ok: the kernel takes the classes' laws from the manifest and their code from the registry"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
for crate in hisim-wiring hisim-config; do
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
echo "GATE ok: hisim-wiring and hisim-config do not depend on pyo3"
cargo fmt --all -- --check || fail "cargo fmt"
# Crates that key cache entries test their keys against this image's Python's producer manifest (D19).
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "cannot write the manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: fmt, clippy -D warnings"
cargo test --workspace --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: cargo test ($(grep -c '^test result: ok' /logs/gate_cargo_test.txt) test binaries)"
(cd energy_system/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
(cd simulator/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of the engine"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
# The golden cases build setups, and a build needs a writable cache directory: the suite clears HISIM_CACHE_*
# (tests/conftest.py), so the tests run in a writable copy whose default cache is the persistent, warm cache volume.
WORKSPACE=/tmp/gate-workspace
rm -rf "$WORKSPACE" && cp -a /workspace/. "$WORKSPACE"/ || fail "cannot copy the checkout"
mkdir -p /home/agent/hisim-cache && rm -rf "$WORKSPACE/hisim/inputs/cache" && ln -sfn /home/agent/hisim-cache "$WORKSPACE/hisim/inputs/cache" || fail "no cache"
export PYTHONPATH="/tmp/gate-site:$WORKSPACE"
python -c "import hisim_rust_engine as m; m.sized_system" || fail "sized_system does not import"
echo "GATE ok: wheel built and imported"

cd "$WORKSPACE" || fail "no workspace"
suite() {  # $1: the test file, $2: the report; every case passes, none skipped
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "$1" > "$2" 2>&1
    summary=$(tail -1 "$2")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
        || fail "$1: $summary (report: $2)"
    echo "GATE ok: $1 ($summary)"
}
HISIM_SIZED_REQUIRED=1 suite tests/rust_twins/test_sized_system.py /logs/gate_sized.txt
HISIM_REALIZED_RECORD_REQUIRED=1 HISIM_REALIZED_RECORD_IMPLEMENTATIONS=rust suite tests/test_rust_realized_record.py /logs/gate_realized_record.txt
HISIM_WIRING_REQUIRED=1 HISIM_WIRING_IMPLEMENTATIONS=rust suite tests/test_rust_wiring.py /logs/gate_wiring.txt
HISIM_WIRING_PLAN_REQUIRED=1 HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust suite tests/test_rust_wiring_plan.py /logs/gate_wiring_plan.txt
HISIM_WIRING_RULES_REQUIRED=1 HISIM_WIRING_RULES_IMPLEMENTATIONS=rust suite tests/test_rust_wiring_rules.py /logs/gate_wiring_rules.txt
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_executor.py > /logs/gate_executor.txt 2>&1
summary=$(tail -1 /logs/gate_executor.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the executor: $summary"
echo "GATE ok: tests/test_rust_executor.py ($summary)"
echo "GATE PASS"
