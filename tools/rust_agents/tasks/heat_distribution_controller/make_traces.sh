#!/usr/bin/env bash
# Record the heat distribution controller task's traces with the agent image: visible ones into traces/, held-out ones
# into holdout/traces/. Each is one run of a recorded energy system with its HeatDistributionController traced
# (HISIM_TRACE_COMPONENTS): behind a buffer, where it sets the circuit's fraction at 900 s, or without one. Run from
# anywhere; needs the image hisim-rust-agent:latest (tools/rust_agents/build_image.py).
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"

record() {  # name setup start end seconds destination
    local name=$1 setup=$2 start=$3 end=$4 seconds=$5 destination=$6
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$setup.energy_system.yaml" "$WORK/$name/"
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_TRACE_COMPONENTS=HeatDistributionController -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml \
        > "$WORK/$name.log" 2>&1 || { echo "FAILED $name:"; tail -5 "$WORK/$name.log"; return 1; }
    mkdir -p "$TASK/$destination"
    # A trace file is named by its component; a run with several systems would give several.
    local files=("$WORK/$name"/results/*/traces/*.jsonl.gz)
    if [ "${#files[@]}" -eq 1 ]; then
        cp "${files[0]}" "$TASK/$destination/$name.jsonl.gz"
        echo "recorded $destination/$name.jsonl.gz"
    else
        for file in "${files[@]}"; do
            cp "$file" "$TASK/$destination/${name}_$(basename "$file")"
            echo "recorded $destination/${name}_$(basename "$file")"
        done
    fi
}

# Visible: the heat-pump household in a January week at 900 s (steps of up to 22 passes, forced ones among them) and two
# March days at 60 s, the district-heating household (no buffer) in a February week at 900 s.
record hp_jan_week_900 household_heatpump_building_sizer 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record hp_mar_2days_60 household_heatpump_building_sizer 2021-03-15T00:00:00 2021-03-17T00:00:00 60 traces &
record district_feb_week_900 household_district_heating_building_sizer 2021-02-01T00:00:00 2021-02-08T00:00:00 900 traces &
# Held out: the gas household in an October week (the heating season starting), the gas-boiler household (no buffer)
# at 60 s in November, the heat-pump household in a July week (out of season).
record gas_oct_week_900 household_gas_building_sizer 2021-10-04T00:00:00 2021-10-11T00:00:00 900 holdout/traces &
record boiler_nov_2days_60 gas_boiler_household 2021-11-15T00:00:00 2021-11-17T00:00:00 60 holdout/traces &
record hp_jul_week_900 household_heatpump_building_sizer 2021-07-05T00:00:00 2021-07-12T00:00:00 900 holdout/traces &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/hp_jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
