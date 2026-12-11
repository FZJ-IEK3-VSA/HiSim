"""M2 batch: two at a time, start only with >= 8 GB available. Usage: batch.py <label> <worktree> <jobs-json>"""
import json, subprocess, time, pathlib, datetime, sys
R = pathlib.Path("WORK_DIR/m4-runs")
label, wt, jobs = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
def avail_gb():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) / 1024 / 1024
running = []
log = open(R / "batch.log", "a")
def finish(p, j):
    w = R / "runs" / f"{label}_{j[0]}_{j[1]}"
    res = w / "result.json"
    line = res.read_text().strip() if res.exists() else json.dumps({"variant": label, "twin": j[0], "dt": j[1], "status": "crashed", "rc": p.returncode})
    with open(R / "years.jsonl", "a") as f:
        f.write(line + "\n")
    log.write(f"{datetime.datetime.now():%H:%M:%S} end {label} {j} rc={p.returncode}\n"); log.flush()
while jobs or running:
    for p, j in list(running):
        if p.poll() is not None:
            finish(p, j); running.remove((p, j))
    if jobs and len(running) < 2 and avail_gb() >= 8:
        j = jobs.pop(0)
        params = j[2] if len(j) > 2 else f"WORK_DIR/m2-runs/params/full_year_{j[1]}s.simulation.yaml"
        p = subprocess.Popen([str(R / "scripts/one.sh"), label, wt, j[0], str(j[1]), params])
        running.append((p, j))
        log.write(f"{datetime.datetime.now():%H:%M:%S} start {label} {j} avail={avail_gb():.1f}GB\n"); log.flush()
        time.sleep(30)
        continue
    time.sleep(5)
log.write(f"ALL DONE {label}\n"); log.flush()
