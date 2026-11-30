#!/usr/bin/env bash
# Gather the traces of the eight whole components' tasks into this task: visible ones into traces/, held-out ones into
# holdout/traces/, each prefixed with its component. Record them first with each task's own make_traces.sh.
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TASKS="$(dirname "$TASK")"
rm -rf "$TASK/traces" "$TASK/holdout/traces"
mkdir -p "$TASK/traces" "$TASK/holdout/traces"
for component in heating_curve heat_distribution heat_pump_controller_dhw dhw_storage heat_distribution_controller \
    heat_pump_controller_sh hot_water_storage battery; do
    for file in "$TASKS/$component"/traces/*.jsonl.gz; do cp "$file" "$TASK/traces/${component}__$(basename "$file")"; done
    for file in "$TASKS/$component"/holdout/traces/*.jsonl.gz; do
        cp "$file" "$TASK/holdout/traces/${component}__$(basename "$file")"
    done
done
echo "gathered $(ls "$TASK/traces" | wc -l) visible and $(ls "$TASK/holdout/traces" | wc -l) held-out traces"
