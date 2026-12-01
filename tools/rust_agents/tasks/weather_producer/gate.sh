#!/usr/bin/env bash
# The gate of the weather producer task (bead 4fhq.62, D19), run by run_agent.py in a fresh container that sees the
# agent's /workspace/rust read-only. Exit 0 accepts the producer. Every check prints a line starting with GATE.
#
# What accepts it (D7, D19 of roadmap/rust_ideas/renovisor_rust_engine_spec.md): the build is clean; the producer's
# frame equals Python's for every case of tests/rust_producers/test_weather_series.py (the labels and every column
# exactly, except the columns the committed harness's TOLERATED table states, which agree within relative 1e-9 /
# absolute 1e-12), and it refuses what Python refuses with Python's class. The harness and its table are not the
# task's to change: the gate runs them from the repository.
set -uo pipefail

CRATE=/workspace/rust/components/weather/calculation
BUILD=/tmp/gate/rust
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f "$CRATE/src/lib.rs" ] || fail "no source in $CRATE"
if grep -rnE '\bunsafe\b' /workspace/rust --include=*.rs; then fail "a crate uses unsafe"; fi
# The task writes the producer's crate and its PyO3 crate and nothing else under rust/; the weather component's own
# crate (rust/components/weather/src) is not the producer's.
changed=$(git -C /workspace status --porcelain --untracked-files=all -- rust \
    | awk '{print $NF}' | grep -vE '^rust/components/weather/calculation/' | grep -v '^rust/Cargo.lock$')
[ -z "$changed" ] || fail "the conversion changed files outside the producer's crates: $changed"
if grep -rn --include=*.rs 'allow(clippy::too_many_lines' /workspace/rust; then fail "a function silences the 100-line limit"; fi
if grep -rn --include=*.rs 'allow(clippy::too_many_arguments' /workspace/rust --exclude-dir=python; then
    fail "a crate silences the 6-argument limit instead of passing a struct"
fi
# The producer computes in memory: it reads the data file and writes nothing (only a bit-exact producer may write under
# Python's key, D19; that is a later step). Test code is exempt: src/tests.rs, and everything from a file's #[cfg(test)] on.
writes=$(find "$CRATE/src" -name '*.rs' ! -name tests.rs | while read -r file; do
    sed '/#\[cfg(test)\]/,$d' "$file" | grep -nE 'fs::write|File::create|OpenOptions|remove_file|fs::rename' | sed "s|^|$file:|"
done)
if [ -n "$writes" ]; then
    echo "$writes"
    fail "the producer writes or deletes a file"
fi
echo "GATE ok: no unsafe, only the producer's crates changed, size limits not silenced, nothing written"

rm -rf /tmp/gate && mkdir -p "$BUILD" && cp -r /workspace/rust/. "$BUILD"/ || fail "cannot copy the crates"
cd "$BUILD" || fail "no workspace"
export CARGO_TARGET_DIR=/tmp/gate-target
for manifest in $(find . -name Cargo.toml -not -path ./Cargo.toml -not -path '*/python/*' -not -path ./python_bridge/Cargo.toml); do
    crate=$(sed -n 's/^name = "\(.*\)"$/\1/p' "$manifest" | head -1)
    if cargo tree --quiet -p "$crate" -e normal | grep -q pyo3; then fail "$crate depends on pyo3"; fi
done
echo "GATE ok: only the PyO3 crates depend on pyo3"
cargo fmt --all -- --check || fail "cargo fmt"
cargo clippy --workspace --all-targets --quiet -- -D warnings || fail "clippy"
echo "GATE ok: fmt, clippy -D warnings"
cargo test -p hisim-weather-calculation --quiet > /logs/gate_cargo_test.txt 2>&1 || { tail -30 /logs/gate_cargo_test.txt; fail "cargo test"; }
tests=$(grep -oE '^test result: ok\. [0-9]+ passed' /logs/gate_cargo_test.txt | awk '{s+=$4} END{print s+0}')
[ "$tests" -gt 0 ] || fail "the producer has no unit test"
echo "GATE ok: cargo test -p hisim-weather-calculation ($tests tests)"
(cd components/weather/calculation/python && maturin build --release --quiet --out /tmp/gate-wheels) || fail "maturin build"
python -m pip install --quiet --no-deps --target /tmp/gate-site /tmp/gate-wheels/hisim_rust_weather_calculation-*.whl || fail "wheel install"
export PYTHONPATH="/tmp/gate-site:/workspace"
python -c "import hisim_rust_weather_calculation" || fail "the module does not import"
echo "GATE ok: wheel built and imported"

cd /workspace || fail "no workspace"
export HISIM_PRODUCER_IMPLEMENTATIONS=rust HISIM_PRODUCER_REQUIRED=1
python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_producers/test_weather_series.py > /logs/gate_harness.txt 2>&1
summary=$(tail -1 /logs/gate_harness.txt)
echo "$summary" | grep -qE "^[0-9]+ passed" && ! echo "$summary" | grep -qE "failed|error|skipped" \
    || fail "the harness: $summary (the report is /logs/gate_harness.txt)"
echo "GATE ok: every frame and refusal agrees with Python's producer ($summary)"
echo "GATE PASS"
