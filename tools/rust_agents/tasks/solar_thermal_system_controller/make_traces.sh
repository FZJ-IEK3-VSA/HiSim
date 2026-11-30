#!/usr/bin/env bash
# Record the solar thermal system controller task's traces with the agent image: three visible ones into traces/, three held-out
# ones into holdout/traces/. Each is one run of a recorded energy system with the solar thermal system's controller traced
# (HISIM_TRACE_COMPONENTS), from the run's first timestep: a whole component replays a trace in order from timestep 0
# (D18). The runs cover both building sizers with a solar thermal system and the gas household, 900 s and 60 s, summer
# and winter weeks. The cache volume is the runs' cache directory. Run from anywhere; needs the image
# hisim-rust-agent:latest (tools/rust_agents/build_image.py) and the cache volume hisim-agent-hisim-cache.
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"
TRACED=SolarThermalSystemController

record() {  # name setup start end seconds destination
    local name=$1 setup=$2 start=$3 end=$4 seconds=$5 destination=$6
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$setup.energy_system.yaml" "$WORK/$name/"
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache -e HISIM_TRACE_COMPONENTS=$TRACED \
        -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml > "$WORK/$name.log" 2>&1 \
        || { echo "the run $name failed:"; tail -20 "$WORK/$name.log"; return 1; }
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component, which a setup may name otherwise than its class.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

record gas_sizer_jul_week_900 household_gas_solar_thermal_building_sizer 2021-07-05T00:00:00 2021-07-12T00:00:00 900 traces &
record heatpump_sizer_apr_2days_60 household_heatpump_solar_thermal_building_sizer 2021-04-12T00:00:00 2021-04-14T00:00:00 60 traces &
record gas_household_jan_week_900 household_gas_solar_thermal 2021-01-11T00:00:00 2021-01-18T00:00:00 900 traces &
record heatpump_sizer_aug_week_900 household_heatpump_solar_thermal_building_sizer 2021-08-02T00:00:00 2021-08-09T00:00:00 900 holdout/traces &
record gas_sizer_jun_2days_60 household_gas_solar_thermal_building_sizer 2021-06-21T00:00:00 2021-06-23T00:00:00 60 holdout/traces &
record gas_household_oct_week_900 household_gas_solar_thermal 2021-10-04T00:00:00 2021-10-11T00:00:00 900 holdout/traces &
wait
for trace in "$TASK"/traces/*.jsonl.gz "$TASK"/holdout/traces/*.jsonl.gz; do
    [ -s "$trace" ] || { echo "missing trace $trace"; exit 1; }
done
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/gas_sizer_jul_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
