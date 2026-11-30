#!/usr/bin/env bash
# The gate of a unit-test conversion (4fhq.68): the crate's code unchanged, its tests free of numbers copied from Python,
# the build clean, and the component's harness with its traces green on the Rust module. Every check prints GATE.
set -uo pipefail
source /task/task.env
CRATE=/workspace/rust/$CRATE_DIR
fail() { echo "GATE FAIL: $*"; exit 1; }

changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust | awk '{print $NF}' \
    | grep -vE "^rust/$CRATE_DIR/" | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the task changed files outside its crate: $changed"
if git -C /workspace status --porcelain -- "rust/$CRATE_DIR" | awk '{print $NF}' | grep -qE "/python/|Cargo.toml$"; then
    fail "the task changed the crate's manifest or its PyO3 crate"
fi
# Every source file's code, up to its #[cfg(test)] line, is byte-identical to the committed one.
while IFS= read -r file; do
    relative=${file#/workspace/}
    case "$relative" in */tests.rs|*/tests/*) continue ;; esac
    committed=$(git -C /workspace show "HEAD:$relative" 2>/dev/null | awk '/#\[cfg\(test\)\]/{exit} {print}')
    current=$(awk '/#\[cfg\(test\)\]/{exit} {print}' "$file")
    [ "$committed" = "$current" ] || fail "$relative changed outside its tests"
done < <(find "$CRATE/src" -name '*.rs' | sort)
echo "GATE ok: only the crate's tests changed"
bash /task/literals.sh "$CRATE" || fail "long literals without a source remain in the test code (above)"
echo "GATE ok: no number copied from Python remains in the tests"

rm -rf /tmp/gate && mkdir -p /tmp/gate/rust && cp -r /workspace/rust/. /tmp/gate/rust/ || fail "cannot copy the crates"
cd /tmp/gate/rust || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json || fail "no producer manifest"
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
cargo test -p "$PACKAGE" --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
tests=$(grep -oE '^test result: ok\. [0-9]+ passed' /logs/gate_cargo_test.txt | awk '{s+=$4} END{print s+0}')
[ "$tests" -gt 0 ] || fail "the crate has no unit test left"
echo "GATE ok: fmt, clippy, cargo test -p $PACKAGE ($tests tests)"
(cd "$CRATE_DIR/python" && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/"$MODULE"-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
cd /workspace || fail "no workspace"
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache HISIM_TWIN_REQUIRED=1 HISIM_TWIN_IMPLEMENTATIONS=rust
HISIM_TWIN_TRACES=/task/traces python -m pytest -p no:cacheprovider -q -n 8 "tests/rust_twins/$TEST_FILE" > /logs/gate_harness.txt 2>&1
summary=$(tail -1 /logs/gate_harness.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error" || fail "the harness: $summary"
echo "GATE ok: harness and trace replays ($summary)"
echo "GATE PASS"
