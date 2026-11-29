#!/usr/bin/env bash
# Build the inspection task of one component (conversion protocol §4.2): run the mechanical checks on a few January
# days of the given energy systems in the agent image, and write tools/rust_agents/tasks/inspect/<name>/ with the
# rendered brief, the gate, the hidden paths and the mechanical report. The task directory is generated, not committed.
#
#   tools/rust_agents/tasks/inspect/make_task.sh heat_pump \
#       hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib \
#       energy_systems/household_heatpump_building_sizer.energy_system.yaml [more energy systems ...]
#
# DAYS (default 3) sets the length of the run. Then:
#   python tools/rust_agents/run_agent.py tools/rust_agents/tasks/inspect/<name> --name inspect-<name>-1 --model-id hy4
set -euo pipefail

[ $# -ge 3 ] || { echo "usage: $0 NAME CLASS ENERGY_SYSTEM [ENERGY_SYSTEM ...]" >&2; exit 2; }
NAME=$1
CLASS=$2
shift 2
DAYS=${DAYS:-3}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
TASK="$HERE/$NAME"
rm -rf "$TASK" && mkdir -p "$TASK"

SETUP_ARGS=()
for setup in "$@"; do SETUP_ARGS+=(--setup "/workspace/$setup"); done
docker run --rm -u "$(id -u):$(id -g)" -v "$REPO:/workspace:ro" -v "$TASK:/out" \
    -v hisim-agent-hisim-cache:/home/agent/hisim-cache -w /tmp hisim-rust-agent:latest \
    python /workspace/tools/rust_agents/inspection.py "$CLASS" "${SETUP_ARGS[@]}" --days "$DAYS" --out /out/report > "$TASK/make_task.log" 2>&1 \
    || { tail -20 "$TASK/make_task.log"; exit 1; }
mv "$TASK/report/mechanical.json" "$TASK/report/mechanical.md" "$TASK/"
rm -rf "$TASK/report"

cp "$HERE/gate.sh" "$HERE/hide.txt" "$TASK/"
: > "$TASK/read_only"
python3 - "$HERE/brief_template.md" "$TASK/brief.md" "$CLASS" "$DAYS" "$@" <<'PY'
import sys
from pathlib import Path

template, out, class_path, days, *setups = sys.argv[1:]
module, _, class_name = class_path.rpartition(".")
Path(out).write_text(Path(template).read_text(encoding="utf-8").format(
    class_path=class_path, class_name=class_name, class_file=module.replace(".", "/") + ".py", days=days,
    setups=", ".join(f"`{Path(setup).name}`" for setup in setups)), encoding="utf-8")
PY
echo "wrote $TASK: $(python3 -c "import json,sys; t=json.load(open('$TASK/mechanical.json'))['totals']; print(t)")"
