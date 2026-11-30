#!/usr/bin/env bash
# Print every float literal with ten or more digits after the point in the test code of the crate at $1 whose line does
# not name its source (`// source:`). Test code: src/tests.rs, files under tests/, and everything from a source file's
# `#[cfg(test)]` line on. Exit 1 when it printed any. (awk only selects the test code; grep -E does the matching, since
# not every awk knows interval expressions.)
crate=$1
found=0
while IFS= read -r file; do
    relative=${file#"$crate"/}
    hits=$(awk -v F="$relative" 'BEGIN{t=(F ~ /(^|\/)tests\.rs$/ || F ~ /^tests\//)} /#\[cfg\(test\)\]/{t=1} t {print FNR ": " $0}' "$file" \
        | grep -E '[0-9]\.[0-9]{10,}' | grep -v '// source:')
    if [ -n "$hits" ]; then
        printf '%s\n' "$hits" | sed "s#^#$relative:#"
        found=1
    fi
done < <(find "$crate" -name '*.rs' -not -path '*/python/*' -not -path '*/target/*' | sort)
exit $found
