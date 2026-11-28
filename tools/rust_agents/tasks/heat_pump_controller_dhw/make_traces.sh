#!/usr/bin/env bash
# Record the hot-water controller task's traces with the agent image: three visible ones into traces/, three
# held-out ones into holdout/traces/. Each is one run of a recorded energy system with the controller traced
# (HISIM_TRACE_COMPONENTS). Run from anywhere; needs the image hisim-rust-agent:latest (tools/rust_agents/build_image.py).
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"
CLASS=MoreAdvancedHeatPumpHPLibControllerDHW

record() {  # name setup start end seconds destination
    local name=$1 setup=$2 start=$3 end=$4 seconds=$5 destination=$6
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$setup.energy_system.yaml" "$WORK/$name/"
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_TRACE_COMPONENTS=$CLASS -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml > "$WORK/$name.log" 2>&1
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component, which a setup may name otherwise than its class.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

# Visible: the heat-pump household in winter at 900 s and 60 s, and the solar-thermal household in June, when the
# tank charges on the energy manager's raise and space heating rarely interrupts a charge.
record hp_jan_week_900 household_heatpump_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record hp_jan_2days_60 household_heatpump_building_sizer 2021-01-12T00:00:00 2021-01-14T00:00:00 60 traces &
record solar_jun_week_900 household_heatpump_solar_thermal_building_sizer 2021-06-07T00:00:00 2021-06-14T00:00:00 900 traces &
# Held out: the household with a car in March, the automatically connected system in October at 60 s, and the
# solar-thermal household at 60 s in April.
record car_mar_week_900 household_heatpump_car_building_sizer 2021-03-08T00:00:00 2021-03-15T00:00:00 900 holdout/traces &
record adc_oct_2days_60 automatic_default_connections 2021-10-11T00:00:00 2021-10-13T00:00:00 60 holdout/traces &
record solar_apr_2days_60 household_heatpump_solar_thermal_building_sizer 2021-04-19T00:00:00 2021-04-21T00:00:00 60 holdout/traces &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/hp_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
