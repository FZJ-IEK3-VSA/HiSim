import sys, re, collections
f = sys.argv[1]
passes = []
cur = None
for line in open(f):
    if line.startswith("STEP"):
        cur = {}; passes.append(cur); continue
    for part in line.strip().split(" | "):
        m = re.match(r"(.*) (\S+) -> (\S+)$", part)
        if m:
            cur[m.group(1)] = (float(m.group(2)), float(m.group(3)))
names = collections.Counter(n for p in passes[-20:] for n in p)
print("passes", len(passes), "outputs moving in last 20 passes:", len(names))
for n, c in names.most_common():
    seq = [(i + 1, p[n][1] - p[n][0], p[n][1]) for i, p in enumerate(passes) if n in p]
    deltas = [d for _, d, _ in seq]
    last = deltas[-12:]
    signs = "".join("+" if d > 0 else "-" for d in last)
    ratios = [abs(last[i + 1] / last[i]) for i in range(len(last) - 1) if last[i] != 0]
    print(f"{n[:80]:80s} n={c:2d} last-signs={signs} |d| ratio med={(sorted(ratios)[len(ratios)//2] if ratios else float("nan")):.3g} last d={last[-1]:.3g} val={seq[-1][2]:.6g}")
