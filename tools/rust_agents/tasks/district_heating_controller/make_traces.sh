#!/usr/bin/env bash
# Record the district heating substation's controller task's traces with the agent image: three visible ones into traces/, three held-out ones into
# holdout/traces/. Each is one run of household_district_heating_building_sizer (the one recorded energy system with a DistrictHeatingController) with the
# DistrictHeatingController traced (HISIM_TRACE_COMPONENTS), from the run's first timestep: a whole component replays a trace in order
# from timestep 0 (D18). The runs marked "exclusive" switch the controller's parallel option off, so the hot water and
# the space heating take turns instead of running together. The runs' cache is the volume the agent's session and the
# gate mount at /home/agent/hisim-cache (HISIM_CACHE_DIRECTORIES). Run from anywhere; needs the image
# hisim-rust-agent:latest (tools/rust_agents/build_image.py).
set -euo pipefail
TASK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TASK/../../../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
chmod 777 "$WORK"
SETUP=household_district_heating_building_sizer

record() {  # name start end seconds destination [exclusive]
    local name=$1 start=$2 end=$3 seconds=$4 destination=$5 variant=${6:-}
    mkdir -p "$WORK/$name" && chmod 777 "$WORK/$name"
    cp "$REPO/energy_systems/$SETUP.energy_system.yaml" "$WORK/$name/"
    if [ "$variant" = exclusive ]; then
        grep -q 'parallel_space_heating_and_dhw_option: true' "$WORK/$name/$SETUP.energy_system.yaml" \
            || { echo "FAILED $name: no option to switch"; return 1; }
        sed -i 's/parallel_space_heating_and_dhw_option: true/parallel_space_heating_and_dhw_option: false/' \
            "$WORK/$name/$SETUP.energy_system.yaml"
    fi
    printf 'start_date: "%s"\nend_date: "%s"\nseconds_per_timestep: %s\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n' \
        "$start" "$end" "$seconds" > "$WORK/$name/period.simulation.yaml"
    docker run --rm -v "$REPO:/workspace:ro" -v "$WORK/$name:/run" -v hisim-agent-hisim-cache:/home/agent/hisim-cache \
        -e HISIM_TRACE_COMPONENTS=DistrictHeatingController -e HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache -w /run hisim-rust-agent:latest \
        python /workspace/hisim/hisim_main.py "/run/$SETUP.energy_system.yaml" /run/period.simulation.yaml \
        > "$WORK/$name.log" 2>&1 || { echo "FAILED $name:"; tail -5 "$WORK/$name.log"; return 1; }
    mkdir -p "$TASK/$destination"
    # The trace file is named by the component; the system has one DistrictHeatingController.
    cp "$WORK/$name"/results/*/traces/*.jsonl.gz "$TASK/$destination/$name.jsonl.gz"
    echo "recorded $destination/$name.jsonl.gz"
}

record jan_week_900 2021-01-04T00:00:00 2021-01-11T00:00:00 900 traces &
record jun_2days_60 2021-06-14T00:00:00 2021-06-16T00:00:00 60 traces &
record oct_week_900_exclusive 2021-10-18T00:00:00 2021-10-25T00:00:00 900 traces exclusive &
record dec_2days_60 2021-12-20T00:00:00 2021-12-22T00:00:00 60 holdout/traces &
record apr_week_900 2021-04-05T00:00:00 2021-04-12T00:00:00 900 holdout/traces &
record feb_2days_60_exclusive 2021-02-01T00:00:00 2021-02-03T00:00:00 60 holdout/traces exclusive &
wait
docker run --rm -v "$REPO:/workspace:ro" -v "$TASK:/task" -w /workspace hisim-rust-agent:latest python -c "
import gzip, json
from hisim.rust_engine.twins import handover_json
handover = json.loads(gzip.open('/task/traces/jan_week_900.jsonl.gz', 'rt').readline())['handover']
open('/task/handover_example.json', 'w').write(json.dumps(json.loads(handover_json(handover)), indent=1, allow_nan=False))"
echo "wrote handover_example.json"
