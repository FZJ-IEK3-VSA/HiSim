#!/usr/bin/env bash
# Copies the counts of computed LoadProfileGenerator households of one job to $COUNTS/$SCOPE; see action.yml, mode upload-counts.
#
# Two origins: the profile store's count in a cache directory (the checkout's .hisim-cache, or one below results/), which scripts and
# child processes write too, and the test session's (--lpg-counts-out), which names the test. A job without any uploads its
# folder with a note, so that the closing job knows it was there.
set -euo pipefail

target="${COUNTS}/${SCOPE}"
rm -rf "${COUNTS}"
mkdir -p "${target}"
echo "The LoadProfileGenerator households computed for ${SCOPE}." > "${target}/README.txt"
number=0
while IFS= read -r -d '' count; do
  number=$((number + 1))
  cp "${count}" "${target}/${number}.jsonl"
done < <(find .hisim-cache results -type f -name '*.jsonl' \( -path '*/lpg/newly_computed/*' -o -path 'results/lpg_newly_computed/*' \) -print0 2>/dev/null | sort -z)
echo "Collected ${number} count(s) for ${SCOPE}."
