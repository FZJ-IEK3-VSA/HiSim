#!/bin/bash
# all.sh RESULTS: every case at 60 s and 900 s, two at a time; WORKTREE decides whether these are the figures before or after
results=$(realpath "$1"); cd "$(dirname "$0")"; export results PYTHONPATH="$WORKTREE" RENOVISOR_LPG_KEY=
run() { python measure.py $1 $2 "$WORK_DIR/$1_$2" 2>&1 | grep -a '^RESULT' >> "$results" || echo "FAILED $*" >> "$results"; rm -rf "$WORK_DIR/$1_$2"; }
export -f run
for c in ${CASES:-nl_off nl_none nl_one nl_full nl_eu35 nl_eu35at35only nl_eu25 nl_eu25at35only nl_vrf ie_none ie_one}; do for s in 900 60; do echo "$c $s"; done; done | xargs -P2 -L1 bash -c 'run "$@"' _
sort -o "$results" "$results"
