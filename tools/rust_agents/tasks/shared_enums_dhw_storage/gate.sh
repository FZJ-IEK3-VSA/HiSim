#!/usr/bin/env bash
# The gate of a shared-enums task (bead 4fhq.79), the declaration gate (bead 4fhq.72) plus no own enum mirror: only the component's crate changed, its declaration equals Python's for
# every instance in every golden setup at 900 s and 60 s, and its own harness with its traces is still green on Rust.
# Every check prints a line starting with GATE.
set -uo pipefail
source /task/task.env
CRATE=/workspace/rust/$CRATE_DIR
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE "^rust/$CRATE_DIR/" | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its crate: $changed"
if git -C /workspace status --porcelain -- "rust/$CRATE_DIR" | awk '{print $NF}' | grep -qE "/python/"; then
    fail "the task changed the crate's PyO3 crate"
fi
if grep -rnE '\bunsafe\b' "$CRATE" --include=*.rs; then fail "the crate uses unsafe"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_lines\|allow(clippy::too_many_arguments' "$CRATE" --exclude-dir=python; then
    fail "a function silences a size limit"
fi
if grep -rnE '\.attributes\b|\.state_types\b|\.state_paths\b|\.extra\b|check_state_kinds' "$CRATE/src"; then
    fail "the crate reads Python's internals from the hand-over"
fi
mirror=$(grep -rnE 'enum (LoadTypes|LoadType|Units|Unit|EnergyRole|EnergyBalanceCarrier|EnvironmentNode|ComponentType|InandOutputType|InstallationLocation|DispatchRule)\b|fn member_name' "$CRATE/src")
[ -z "$mirror" ] || fail "the crate still mirrors a shared enum: $mirror"
if grep -rnE 'DeclaredInput \{|DeclaredOutput \{|EnergyPortDeclaration \{' "$CRATE/src"; then
    fail "the crate builds a declared port as a struct literal instead of with the shared constructors"
fi
echo "GATE ok: only the crate changed, no unsafe, no silenced limits, no internals, no own enum mirror"

rm -rf /tmp/gate && mkdir -p /tmp/gate/rust && cp -r /workspace/rust/. /tmp/gate/rust/ || fail "cannot copy the crates"
cd /tmp/gate/rust || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "no producer manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test -p "$PACKAGE" --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
echo "GATE ok: fmt, clippy, cargo test -p $PACKAGE"
(cd "$CRATE_DIR/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/"$MODULE"-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import $MODULE" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd /workspace || fail "no workspace"
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_DECLARATIONS_TWINS=$TWIN HISIM_DECLARATIONS_REQUIRED=$TWIN python -m pytest -p no:cacheprovider -q -rfE \
    tests/rust_twins/test_declarations.py -k test_the_rust_declaration_is_python_s > /logs/gate_declarations.txt 2>&1
summary=$(tail -1 /logs/gate_declarations.txt)
echo "$summary" | grep -qE "^1 passed" || fail "the declarations: $summary"
echo "GATE ok: the declaration of every instance in every golden setup is Python's ($summary)"
HISIM_TWIN_REQUIRED=1 HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 -rfE "tests/rust_twins/$TEST_FILE" > /logs/gate_harness.txt 2>&1
summary=$(tail -1 /logs/gate_harness.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the harness: $summary"
echo "GATE ok: the component's harness and traces ($summary)"
echo "GATE PASS"
