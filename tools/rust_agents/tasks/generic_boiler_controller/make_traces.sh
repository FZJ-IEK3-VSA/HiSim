#!/usr/bin/env bash
# Record the generic boiler controller task's traces with the agent image: three visible ones into traces/, four held-out ones
# into holdout/traces/. Each is one run of a recorded energy system with the boiler's controller traced
# (HISIM_TRACE_COMPONENTS), from the run's first timestep: a whole component replays a trace in order from timestep 0
# (D18). The runs cover the modulating and the on/off controller, 900 s and 60 s, a controller without hot water
# (basic_household_only_heating) and one beside a boiler on the heat distribution system's flow (gas_boiler_household,
# pumps_space_heating_loop false). Run from anywhere; needs the image hisim-rust-agent:latest
# (tools/rust_agents/build_image.py) and the cache volume hisim-agent-hisim-cache.
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"
TRACED=GenericBoilerController

record() {  # name setup start end seconds destination [first:last traced steps]
    local name=$1 setup=$2 start=$3 end=$4 seconds=$5 destination=$6 steps=${7:-}
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$setup.energy_system.yaml" "$WORK/$name/"
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache -e HISIM_TRACE_COMPONENTS=$TRACED -e HISIM_TRACE_STEPS="$steps" \
        -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml > "$WORK/$name.log" 2>&1 \
        || { echo "the run $name failed:"; tail -20 "$WORK/$name.log"; return 1; }
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component, which a setup may name otherwise than its class.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

record gas_jan_week_900 household_gas_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record pellets_feb_2days_60 household_pellets_building_sizer 2021-02-08T00:00:00 2021-02-10T00:00:00 60 traces &
record hydrogen_apr_week_900 household_hydrogen_boiler_building_sizer 2021-04-12T00:00:00 2021-04-19T00:00:00 900 traces &
record oil_oct_2days_60 household_oil_building_sizer 2021-10-18T00:00:00 2021-10-20T00:00:00 60 holdout/traces &
record wood_chips_dec_week_900 household_wood_chips_building_sizer 2021-12-06T00:00:00 2021-12-13T00:00:00 900 holdout/traces &
record only_heating_mar_week_900 basic_household_only_heating 2021-03-01T00:00:00 2021-03-08T00:00:00 900 holdout/traces &
record no_pump_nov_week_900 gas_boiler_household 2021-11-08T00:00:00 2021-11-15T00:00:00 900 holdout/traces &
wait
for trace in "$TASK"/traces/*.jsonl.gz "$TASK"/holdout/traces/*.jsonl.gz; do
    [ -s "$trace" ] || { echo "missing trace $trace"; exit 1; }
done
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/gas_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
