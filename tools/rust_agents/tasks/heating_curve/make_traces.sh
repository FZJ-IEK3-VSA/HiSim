#!/usr/bin/env bash
# Record the heating curve task's traces with the agent image: three visible ones into traces/, three
# held-out ones into holdout/traces/. Each is one run of a recorded energy system with the controller traced
# (HISIM_TRACE_COMPONENTS). Run from anywhere; needs the image hisim-rust-agent:latest (tools/rust_agents/build_image.py).
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"
CLASS=HeatingCurveController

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

# Visible: the heat-pump household in January at 900 s and in March at 60 s (the energy manager's raise on PV surplus),
# and the gas household across the end of the heating season in May.
record hp_jan_week_900 household_heatpump_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record hp_mar_2days_60 household_heatpump_building_sizer 2021-03-15T00:00:00 2021-03-17T00:00:00 60 traces &
record gas_may_week_900 household_gas_building_sizer 2021-05-10T00:00:00 2021-05-17T00:00:00 900 traces &
# Held out: the electric-heating household (direct room heating, a radiator curve) in February, district heating at
# 60 s in October, and the only-heating household in a July week.
record elec_feb_week_900 household_electric_heating_building_sizer 2021-02-08T00:00:00 2021-02-15T00:00:00 900 holdout/traces &
record dh_oct_2days_60 household_district_heating_building_sizer 2021-10-11T00:00:00 2021-10-13T00:00:00 60 holdout/traces &
record heating_jul_week_900 basic_household_only_heating 2021-07-05T00:00:00 2021-07-12T00:00:00 900 holdout/traces &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/hp_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
