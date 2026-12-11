#!/bin/bash
# The ER89 matrix: the 60 heat-pump P-valve week runs of the 709 -> 83 comparison (15 house/emitter pairs x jan, oct x
# 60, 900 s) per variant, then year runs at 900 s for the PV figures. Two runs at a time.
cd WORK_DIR/er89-measure
pairs="02.001:r70 06.001:r70 02.002:r70o 02.003:r70o 06.002:r70o 06.003:r70o 02.002:r55 02.003:r55 06.002:r55 06.003:r55 02.002:f35 02.003:f35 06.002:f35 06.003:f35 12.001:f35"
variants=${VARIANTS:-"pvnl pvlat pvh200 pvh500 pvh1000 pvh2000"}
jobs_file=$(mktemp)
for v in $variants; do for p in $pairs; do for per in jan oct; do for dt in 60 900; do
  [ -f runs/${p%%:*}_hp_${p##*:}_${per}_${dt}_${v}/q1_steps.csv.gz ] || echo "${p%%:*} hp ${p##*:} $per $dt $v" >> $jobs_file
done; done; done; done
for v in ${YEAR_VARIANTS:-$variants}; do for p in 02.002:r70o 06.003:r70o 12.001:f35; do
  [ -f runs/${p%%:*}_hp_${p##*:}_year_900_${v}/q1_steps.csv.gz ] || echo "${p%%:*} hp ${p##*:} year 900 $v" >> $jobs_file
done; done
wc -l < $jobs_file
xargs -P 2 -L 1 scripts/run_one.sh < $jobs_file
rm -f $jobs_file
