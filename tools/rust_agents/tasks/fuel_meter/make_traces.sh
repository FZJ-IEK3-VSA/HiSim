#!/usr/bin/env bash
# Record the fuel meter task's traces with the agent image: three visible ones into traces/, three held-out ones
# into holdout/traces/. Each is one run of a recorded energy system with the fuel meter traced
# (HISIM_TRACE_COMPONENTS), from the run's first timestep: a whole component replays a trace in order from timestep 0
# (D18). Run from anywhere; needs the image hisim-rust-agent:latest
# (tools/rust_agents/build_image.py).
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"

record() {  # name setup start end seconds destination [first:last traced steps]
    local name=$1 setup=$2 start=$3 end=$4 seconds=$5 destination=$6 steps=${7:-}
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$setup.energy_system.yaml" "$WORK/$name/"
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_TRACE_COMPONENTS=FuelMeter -e HISIM_TRACE_STEPS="$steps" -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml > "$WORK/$name.log" 2>&1
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component, which a setup may name otherwise than its class.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

record oil_jan_week_900 household_oil_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record pellets_jun_2days_60 household_pellets_building_sizer 2021-06-14T00:00:00 2021-06-16T00:00:00 60 traces &
record district_mar_900 household_district_heating_building_sizer 2021-03-01T00:00:00 2021-03-08T00:00:00 900 traces &
record wood_chips_nov_900 household_wood_chips_building_sizer 2021-11-08T00:00:00 2021-11-15T00:00:00 900 holdout/traces &
record oil_oct_60 household_oil_building_sizer 2021-10-18T00:00:00 2021-10-20T00:00:00 60 holdout/traces &
record district_jul_60 household_district_heating_building_sizer 2021-07-12T00:00:00 2021-07-14T00:00:00 60 holdout/traces &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/oil_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
