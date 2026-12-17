# HPC Harness (REST job distribution)

Runs large batches (10 000+) of simulations across many HPC compute nodes:
one long-lived **queue server** (FastAPI + SQLite) hands out jobs over HTTP to a
fleet of Slurm-started **workers**, each running a warm pool of forked child
interpreters. Full design: [`roadmap/hpc_harness_spec.md`](../../roadmap/hpc_harness_spec.md)
(Draft v2). Replaces the retired MPI harness that lived in
`hisim/hpc_harness/`.

Key properties (spec references):

- **Fenced leases** — every lease carries an attempt number; stale reports from
  resurrected workers are rejected, duplicate replays are absorbed (§5.1).
- **Attempt staging dirs** — each attempt runs in `results/.staging/…attempt-N/` and is
  atomically renamed to the canonical dir only on verified success (§4.8).
- **Fork-server** — heavy imports happen once per node in a single-threaded spawner;
  all warm children are forked there, never from the threaded parent (§4.3).
- **Program-agnostic** — HiSim is just one `Runner`; other programs plug in via the
  `hpc_harness.runners` entry-point group or `register_runner()` (§4.4).
- **Two DBs** — durable core DB (server-local WAL + shared-FS snapshots) and a
  disposable logging DB you can purge anytime (§6).
- **Autoscaler, circuit breaker, memory auto-raise, dashboard** (§13.1, §8.1, §4.6, §10).

## Quick start

```bash
# 1. On the login node: start the server (publishes server.url to the shared FS)
cd scripts
python -m hpc_harness server --config server.json

# 2. Submit jobs
python scripts/hpc_harness/submit_energy_systems.py \
    --server-url-file /project/run/server.url --batch run1 \
    --energy-system-dir energy_systems --name-filter building_sizer \
    --sim-params simulation_parameters/2021_minutely_plots.simulation.yaml

# 3. Start workers (or enable the autoscaler in server.json)
sbatch hpc_harness/slurm/worker.sbatch            # one exclusive node each
./hpc_harness/slurm/submit-workers.sh 20          # twenty of them

# 4. Watch: open http://<server>:8080/  (or `python -m hpc_harness status ...`)
```

## Cache directories on the cluster

The building-sizer setups no longer probe for or name a cache path; every run takes its cache
directories from `SimulationParameters.cache_locations()`, which reads the parameters' own
`cache_directories`, else `HISIM_CACHE_DIRECTORIES`, else `cache_dir_path`. On the FZJ cluster the
setting replacing the two old hard-coded directories is
`HISIM_CACHE_DIRECTORIES=/benchtop/2024-k-rieck-hisim/hisim_inputs_cache/:/benchtop/2024-k-rieck-hisim/lpg-utsp-cache`
(inputs cache first, LPG/UTSP cache second): entries are read from both in that order, existing LPG
entries in `lpg-utsp-cache` remain readable, and new entries (including new LPG entries) are written
to the first writable directory (`hisim_inputs_cache/`). `CacheLocations` declares both directories
to the calculation's write guard. Set it in the environment of the server and every worker.

## Systematic test: all declarative energy systems

`submit_energy_systems.py` enqueues every runnable `energy_systems/*.energy_system.yaml`
(the `*.grouped.energy_system.yaml` variants are skipped — they describe the same
household as the flat twin beside them) as a job under the `hisim` runner, paired with
one shared `*.simulation.yaml` or `*.simulation.json` that fixes the period, the
resolution and the post-processing:

```bash
python scripts/hpc_harness/submit_energy_systems.py --server-url-file /project/run/server.url
python scripts/hpc_harness/submit_energy_systems.py ... --name-filter household
```

The payload of one such job is `{"energy_system": …, "sim_params": …}`, run through
`hisim.energy_system.executor.run_energy_system` with the result directory the harness
assigned. Workers must serve the `hisim` runner.

## Systematic test: all Python system setups

`submit_system_setups.py` enqueues every `system_setups/*.py` as a job under the
`hisim_setup` runner, with a forced simulation duration (default **one week**, 60 s
timesteps) so the whole matrix is comparable:

```bash
python scripts/hpc_harness/submit_system_setups.py --server-url-file /project/run/server.url
python scripts/hpc_harness/submit_system_setups.py ... --duration full_year   # new batch later
```

Workers for these jobs must serve that runner: `python -m hpc_harness worker ...
--runner hisim_setup` (the server only leases jobs matching a worker's runner).
Success is HiSim's own end-of-run marker `finished.flag`. Because HiSim uses
process-global singletons, consider a low `max_jobs_per_child` (1–5) for this runner
so sequential setups can't leak state into each other.

Config templates: `server.example.json`, `worker.example.json`. Auth: set
`HARNESS_TOKEN` in the environment of the server, workers, and submit CLI — GET
endpoints and the dashboard are open on the cluster network; every mutation needs the
token (§11). Console capture from the dashboard requires the token too; without a
token configured the buttons work as-is.

## Layout

```
hpc_harness/
  config.py     ServerConfig / WorkerConfig (JSON + CLI overrides)
  db.py         core DB: tasks/attempts/workers/slurm_submissions, fenced lease/report
  logdb.py      disposable logging DB: metrics, shipped logs, console snapshots
  client.py     HTTP client with retry/backoff + lease replay
  run_one.py    run exactly one HiSim energy system through the declarative executor
  runners/      Runner protocol + registry; hisim + generic subprocess runners
  worker/       spawner (fork-server), warm_pool, child loop, gates, log shipping
  server/       FastAPI app, service (queue logic + reconciliation), writer thread,
                memcheck, circuit breaker, ETA, autoscaler, dashboard
  slurm/        server.sbatch (fallback), worker sbatch files, submit-workers.sh
```

Note vs the spec's module map (§14): the reaper, reconciliation, and snapshot logic
live as methods on `server/service.py` (`reap()`, `heartbeat()`, `snapshot()`) rather
than separate modules — same behaviour, fewer moving parts.

## Development

Windows note: everything under `worker/` (except `metrics`/`logbuffer` helpers) needs
POSIX `fork` — develop/test the worker under WSL or Linux CI. Server, DB, and client
are OS-independent; their tests run anywhere:

```bash
pytest tests/test_hpc_harness_db.py tests/test_hpc_harness_server.py \
       tests/test_hpc_harness_autoscaler.py tests/test_hpc_harness_circuit.py \
       tests/test_hpc_harness_config.py tests/test_hpc_harness_eta.py \
       tests/test_hpc_harness_logbuffer.py tests/test_hpc_harness_memcheck.py \
       tests/test_hpc_harness_run_one.py tests/test_hpc_harness_runners.py \
       tests/test_hpc_harness_warm_pool.py tests/test_hpc_harness_worker_idle.py
pytest -m harness       # integration tests (Linux only)
```

Install extras: `pip install -e .[hpc]` (fastapi, uvicorn, httpx, psutil).
