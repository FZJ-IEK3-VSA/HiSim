"""Compare two pickled result frames column by column, bit for bit. Usage: bitcompare.py before.pkl after.pkl"""
import sys
import numpy as np
import pandas as pd

before, after = pd.read_pickle(sys.argv[1]), pd.read_pickle(sys.argv[2])
common = [c for c in before.columns if c in after.columns]
only_before = [c for c in before.columns if c not in after.columns]
only_after = [c for c in after.columns if c not in before.columns]
assert before.index.equals(after.index)
differing = []
for c in common:
    a, b = before[c].to_numpy(), after[c].to_numpy()
    if a.dtype.kind == "f" and b.dtype.kind == "f":
        same = np.array_equal(a.view(np.int64), b.view(np.int64))
    else:
        same = np.array_equal(a, b)
    if not same:
        differing.append(c)
print(f"rows {len(before)}, common columns {len(common)}, bit-identical {len(common) - len(differing)}, differing {len(differing)}")
print("only before:", only_before)
print("only after:", only_after)
for c in differing[:20]:
    print("DIFF", c, float(np.nanmax(np.abs(before[c].to_numpy(dtype=float) - after[c].to_numpy(dtype=float)))))
