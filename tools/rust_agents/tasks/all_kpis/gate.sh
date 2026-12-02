#!/usr/bin/env bash
# The gate of the all_kpis.json task (bead 4fhq.37.6): only the post-processing crate, the shared crate's JSON writer,
# the caching crate's JSON module and the engine module's bindings changed, Rust's all_kpis.json equals Python's for
# every compared golden run, and the parts it builds on stay Python's. Every
# check prints a line starting with GATE.
set -uo pipefail
source /task/task.env
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE '^rust/postprocessing/' | grep -vE '^rust/simulator/python/(src/lib\.rs|Cargo\.toml)$' \
    | grep -vE '^rust/component/(src/python_json\.rs|src/lib\.rs|Cargo\.toml)$' | grep -vE '^rust/caching/(src/python_json\.rs|Cargo\.toml)$' \
    | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside the paths the brief allows: $changed"
if grep -rnE '\bunsafe\b' /workspace/rust/postprocessing --include=*.rs; then fail "the crate uses unsafe"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_lines\|allow(clippy::too_many_arguments' /workspace/rust/postprocessing; then
    fail "a function silences a size limit"
fi
echo "GATE ok: only the post-processing crate and the engine's bindings changed, no unsafe, no silenced limits"

rm -rf /tmp/gate && mkdir -p /tmp/gate/rust && cp -r /workspace/rust/. /tmp/gate/rust/ || fail "cannot copy the crates"
cd /tmp/gate/rust || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "no producer manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test -p "$PACKAGE" -p hisim-component -p hisim-cache --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: fmt, clippy, cargo test of $PACKAGE, hisim-component and hisim-cache"
(cd "$ENGINE_DIR" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
(cd caching/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build of the caching module"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import hisim_rust_engine as m; m.all_kpis_json" || fail "all_kpis_json does not import"
echo "GATE ok: wheel built, all_kpis_json imports"

cd /workspace || fail "no workspace"
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
check() {  # check <name> <log> <variable> <test file> <what>
    env "$3=1" python -m pytest -p no:cacheprovider -q -n 8 -rfE "$4" > "/logs/$2" 2>&1
    summary=$(tail -1 "/logs/$2")
    echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" || fail "$1: $summary"
    echo "GATE ok: $5 ($summary)"
}
check "all_kpis.json" gate_all_kpis.txt HISIM_ALL_KPIS_REQUIRED tests/rust_twins/test_all_kpis.py \
    "all_kpis.json of every compared run is Python's"
check "the cost entries" gate_cost_kpis.txt HISIM_COST_KPIS_REQUIRED tests/rust_twins/test_cost_kpis.py \
    "the cost and emission entries are still Python's"
check "the general KPIs" gate_general_kpis.txt HISIM_GENERAL_KPIS_REQUIRED tests/rust_twins/test_general_kpis.py \
    "the general KPIs are still Python's"
check "the cost tables" gate_tables.txt HISIM_TABLES_REQUIRED tests/rust_twins/test_opex_capex_tables.py \
    "the cost tables are still Python's"
HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q -rfE tests/test_rust_cost_helpers.py > /logs/gate_helpers.txt 2>&1
summary=$(tail -1 /logs/gate_helpers.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the cost helpers: $summary"
echo "GATE ok: the shared cost helpers are still Python's ($summary)"
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/test_rust_cache_keys.py > /logs/gate_cache_keys.txt 2>&1
summary=$(tail -1 /logs/gate_cache_keys.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the cache keys: $summary"
echo "GATE ok: the cache keys are still Python's ($summary)"
echo "GATE PASS"
