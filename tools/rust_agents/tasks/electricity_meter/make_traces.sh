#!/usr/bin/env bash
# Record the electricity meter task's traces with the agent image: three visible ones into traces/, three held-out ones
# into holdout/traces/. Each is one run of a recorded energy system with the electricity meter traced
# (HISIM_TRACE_COMPONENTS); two of them start tracing after the first step (HISIM_TRACE_STEPS), so their replay starts
# from a twin that never ran timestep 0. Run from anywhere; needs the image hisim-rust-agent:latest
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
    # HISIM_CACHE_DIR is retired (HISIM_CACHE_DIRECTORIES alone names the cache); an empty value keeps an image whose
    # entrypoint still sets it from failing the run.
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_CACHE_DIR= -e HISIM_TRACE_COMPONENTS=ElectricityMeter -e HISIM_TRACE_STEPS="$steps" -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml > "$WORK/$name.log" 2>&1
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component, which a setup may name otherwise than its class.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

record hp_jan_week_900 household_heatpump_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record hp_jun_2days_60 household_heatpump_building_sizer 2021-06-14T00:00:00 2021-06-16T00:00:00 60 traces 600: &
record dynamic_jul_900 dynamic_components 2021-07-12T00:00:00 2021-07-19T00:00:00 900 traces &
record car_oct_60 household_heatpump_car_building_sizer 2021-10-18T00:00:00 2021-10-20T00:00:00 60 holdout/traces &
record air_aug_900 air_conditioned_house 2021-08-02T00:00:00 2021-08-09T00:00:00 900 holdout/traces &
record electrolyzer_apr_900 electrolyzer_with_renewables 2021-04-05T00:00:00 2021-04-12T00:00:00 900 holdout/traces 100: &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/hp_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
