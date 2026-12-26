#!/bin/bash
# all.sh: every run of the record, two at a time; writes season.txt (the tables of the note) and days.txt (a few days)
cd "$(dirname "$0")"; export PYTHONPATH="$WORKTREE" RENOVISOR_LPG_KEY=
run() { AIM=$1 PART_LOAD_ABOVE=$2 python measure.py houses/$3.energy_system.yaml $4 $5 $6 "$WORK_DIR/$1_$2_$3_$4_$6" 2>&1 | grep -a '^RESULT' >> "$7" || echo "FAILED $*" >> "$7"; rm -rf "$WORK_DIR/$1_$2_$3_$4_$6"; }
export -f run
{
  for share in 0.1 0.35 0.65; do for s in 60 900 3600; do echo "built 600 aachen_$share 2021-05-01 2021-10-01 $s season.txt"; done; done
  for share in 0.1 0.37 0.65; do for s in 60 900 3600; do echo "built 600 seville_$share 2021-01-01 2022-01-01 $s season.txt"; done; done
  for h in aachen_0.35 aachen_0.65; do echo "first 600 $h 2021-05-01 2021-10-01 900 season.txt"; done
  for h in seville_0.37 seville_0.65; do echo "first 600 $h 2021-01-01 2022-01-01 900 season.txt"; done
  for s in 900 3600; do echo "built 3600 aachen_0.35 2021-05-01 2021-10-01 $s season.txt"; done
  for w in "seville_0.37 2021-07-05 2021-07-12" "seville_0.37 2021-01-04 2021-01-11" "aachen_0.35 2021-06-14 2021-06-21" "aachen_0.35 2021-07-05 2021-07-12" \
           "aachen_0.35 2021-08-02 2021-08-09" "aachen_0.35 2021-07-01 2021-07-29"; do
    for s in 60 900 3600; do echo "built 600 $w $s days.txt"; done; echo "first 600 $w 900 days.txt"
  done
} | xargs -P2 -L1 bash -c 'run "$@"' _
sort -o season.txt season.txt; sort -o days.txt days.txt
