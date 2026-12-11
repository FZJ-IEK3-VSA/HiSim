#!/bin/bash
# Draw every layout in layouts/ from its run in runs/ into figures/; print the overlap count per system.
cd WORK_DIR/sankey-matplotlib-proto
for layout in layouts/[!_]*.yaml; do
  stem=$(basename $layout .yaml)
  printf "%-52s " $stem
  python draw_sankey.py runs/$stem $layout figures/$stem 2>&1 | tail -1
done
