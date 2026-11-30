#!/usr/bin/env bash
# Record the PV system task's traces with the agent image: visible ones into traces/, held-out ones into holdout/traces/.
# Each is one run of a recorded energy system with its PVSystem traced (HISIM_TRACE_COMPONENTS). The runs' cache is the
# volume the agent's session and the gate mount at /home/agent/hisim-cache (HISIM_CACHE_DIRECTORIES), so the whole PV
# system replaying a trace finds its entry under the cache directories its hand-over names; the hand-over carries the
# weather's key digest the run's weather published (D20). Run from anywhere; needs the image hisim-rust-agent:latest
# (tools/rust_agents/build_image.py).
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
        -e HISIM_TRACE_COMPONENTS=PVSystem -e HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$setup.energy_system.yaml" /run/period.simulation.yaml \
        > "$WORK/$name.log" 2>&1 || { echo "FAILED $name:"; tail -5 "$WORK/$name.log"; return 1; }
    mkdir -p "$TASK/$destination"
    # A trace file is named by its component; a run with several PV systems would give several.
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

# Visible: the heat-pump household in the first January week and a June week at 900 s, two March days at 60 s.
record hp_jan_week_900 household_heatpump_building_sizer 2021-01-01T00:00:00 2021-01-08T00:00:00 900 traces &
record hp_jun_week_900 household_heatpump_building_sizer 2021-06-14T00:00:00 2021-06-21T00:00:00 900 traces &
record hp_mar_2days_60 household_heatpump_building_sizer 2021-03-15T00:00:00 2021-03-17T00:00:00 60 traces &
# Held out: the gas household in the last December week at 900 s, the district-heating household on two July days at
# 60 s, the electric-heating household in a September week at 3600 s.
record gas_dec_week_900 household_gas_building_sizer 2021-12-24T00:00:00 2021-12-31T00:00:00 900 holdout/traces &
record dh_jul_2days_60 household_district_heating_building_sizer 2021-07-05T00:00:00 2021-07-07T00:00:00 60 holdout/traces &
record elec_sep_week_3600 household_electric_heating_building_sizer 2021-09-13T00:00:00 2021-09-20T00:00:00 3600 holdout/traces &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/hp_jun_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
