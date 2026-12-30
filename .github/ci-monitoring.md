# CI resource monitoring

Tracks what the repository's CI costs and, more usefully, what changed: which jobs got slower
or hungrier than they were, which are close to the runner's memory limit, and where the
runner-minutes go.

**To read it:** open the newest [`ci-usage`](workflows/ci-usage.yml) run and read its job
summary. That is the whole interface — nothing is committed to the repository.

**To see one job's own numbers:** open the job and scroll to the bottom of its summary. Every
job prints its own wall time, CPU time, peak memory and the free disk space it leaves the moment it ends, including jobs on
pull-request branches, which the hourly trend does not sweep.

## What is measured where

| number | source | coverage |
| --- | --- | --- |
| wall time per job and per step | GitHub jobs API | every job of every run, retroactively |
| peak memory | cgroup `memory.peak`, via the resource-monitor action | jobs with a checkout |
| real CPU time | cgroup `cpu.stat`, same action | jobs with a checkout |
| free disk space | the disks behind `/` and the workspace at the end of the job, same action | jobs with a checkout |

GitHub reports none of the last three anywhere, which is why the action exists. It reports the
first, so no instrumentation is needed for durations and the report covers history that
predates this monitoring.

Pull requests whose changes are metadata-only (for example root or roadmap Markdown other than
`roadmap/templates/component_record_template.md`, `.github/*.md`, or beads) still register about ten lightweight
path-gate and summary jobs, which report green, but run no simulation and no linter. Edits to
`roadmap/templates/component_record_template.md` or `hisim/**/RECORD_*.md` run tests and static quality checks
without goldens, RenoVisor, or Sphinx docs; `docs/**` still runs the Sphinx docs build. `scripts/ci_changes.py` is the single
source of that path decision. Only `tests (pants)` runs on every pull request and takes from its cache what the change cannot affect;
the workflow-level path triggers stay unfiltered so branch-protection checks never stall in `Expected`.

The billing endpoint (`/actions/runs/{id}/timing`) is deliberately not consulted. This
repository is public, Actions minutes are therefore free, and the endpoint answers that every
run cost zero. "Runner-minutes" here means wall-clock time on a runner, computed from job
timestamps — the thing that actually costs something, in queueing and in how long a pull
request waits.

## Adding the monitor to a new job

Two steps, next to the checkout and at the end:

```yaml
    - uses: actions/checkout@v6
    - name: Start the resource monitor
      uses: ./.github/actions/resource-monitor
      with:
        mode: start
        scope: ${{ matrix.name }}      # omit for a job with no matrix siblings
    ...
    - name: Report the resource usage
      if: always()                     # a job killed for running out of memory is the one that matters
      uses: ./.github/actions/resource-monitor
      with:
        mode: report
        scope: ${{ matrix.name }}      # must match the start call
```

The probe cannot fail a job: every error is caught, reported as a `::warning::` and exited 0.
A job without a checkout cannot use the action at all, since the action itself lives in the
repository; the four `summary` jobs are in that position and are covered for duration only.

## What gets flagged

Thresholds live in `RegressionRules` in `scripts/ci_usage_report.py`:

- **slower**: median duration up ≥ 35% *and* ≥ 45 s, over ≥ 3 recent and ≥ 5 baseline runs
- **hungrier**: median peak memory up ≥ 25% *and* ≥ 512 MB
- **near the limit**: any job reaching ≥ 85% of the runner's RAM (16 GB on `ubuntu-latest`)
- **holding a runner idle**: ≥ 5 min jobs using < 35% of the runner's cores

Before those, the report states the outcome of the last **weekly cold-cache run**
(`weekly-cold-cache.yml`, Mondays 05:00 UTC: tests, golden-check and golden-year without the inputs
cache), with its failed jobs by name. It is the one run that exercises the code a warm cache skips
(weather download, local LoadProfileGenerator calculation, PV and building series), so its failure
gets its own line rather than a dent in a median. The cold run's jobs are recorded under its own
workflow name, `weekly cold cache`, so their cold durations stay out of the warm jobs' baselines.
The last run of the **assembly nightly tier** (`assemblies-nightly.yml`, daily at 02:00 UTC) gets
the same line, since no pull request runs it and its failure would otherwise show only on the
Actions page.

A failed or missing scheduled run also turns the check `nightly-status` red on every pull request
(`nightly-status.yml`, `scripts/nightly_status.py`), whatever the pull request changes. After the fix is on
main, start the failed workflow there by hand; the check passes on the next push or re-run.

The last of those is the one that caught the full-year golden gate. `golden-year.yml` used to
wait for `quality`, `tests` and `golden-check` in an ordinary job that polled the runs API, so
the wait held a runner: 28 idle minutes in a good run, an hour when it timed out, once per pull
request. Now no job waits for the full years to start: on a pull request each of the 16 jobs of
`tests-pants.yml` runs its share of them after its other tests, and `golden-year.yml` runs nightly. A wait that costs a runner is a bug, not a cost.

The week gate runs as shards (`scripts/golden_matrix.py --shards 4`): four jobs per week, each running
four pairs at once (`golden_check.py --jobs 4 --pairs ...`). A shard is expected to use
all four cores, so "holding a runner idle" on one of them means a pair ran far past its weight
(`"seconds"` in `scripts/golden_config.json`), and a shard near the memory limit means a pair
outgrew its horizon's `PAIRS_AT_ONCE`. The full-year gate runs one job per 60 s pair instead
(`golden_matrix.py --runs`, 23 solo jobs plus four 900 s shards), so its wall time is its slowest run;
such a job uses one core of four by design,
and a long one is flagged as holding a runner idle without anything being wrong.

The slow pytest shards are split over several jobs (`tests/ci_split.py`, `--ci-group k/n`):
`extendedbase` as three jobs of two workers, `extendedbase2` as two serial jobs. A split job
that runs far longer than its siblings means the weights in `tests/ci_durations.json` are stale;
each split job uploads its measured seconds per unit (`ci-durations-<job>`), and the docstring of
`tests/ci_split.py` says how to merge them into the table.

Both a proportional and an absolute threshold have to be crossed, and only successful runs
form a baseline. Shared runners vary by tens of percent for reasons nobody controls, a
cancelled run says nothing about cost, and a report that flags either is one people stop
opening.

## Running the collector by hand

```bash
GH_TOKEN=<a token with actions:read> python3 scripts/ci_usage_report.py \
    --window-days 30 --recent-days 3 --out report.md --index ci-usage-index.json
```

Without a token it runs unauthenticated at 60 requests/hour, which is enough to try but not
to sweep. Useful flags: `--memory-branch ''` collects memory artifacts from every branch
rather than `main` alone, `--max-requests` (500 by default) and `--max-artifact-downloads`
(250) cap the sweep.

## Why the sweep is hourly and incremental

At roughly 150 runs a day and ten jobs each, re-reading a month would want some 9,000 API
requests; `GITHUB_TOKEN` allows 1,000 an hour, shared with every other workflow calling the
API in that hour. So each sweep downloads the previous sweep's index from its own artifact,
reads only runs newer than its watermark (less an eight-hour overlap, for runs still in flight
during the last sweep), prunes to the window and uploads it again. An hour in which nothing
was pushed costs a handful of requests, and the request cap is 500.

Hourly rather than nightly because of the artifacts. Memory artifacts are the expensive half —
one download each, and the golden workflows uploaded 66 per push to `main` before they were
sharded, and golden-year's one job per 60 s run plus four 900 s shards upload about 35 again — so a
single sweep a day could never keep up with them, and they are collected for `main` and for
flagged jobs rather than for everything. Pull-request jobs still produce and print their own
numbers; they just don't feed the trend.

A record whose artifact has not been collected within 24 hours
(`RESOURCE_COLLECTION_DEADLINE`) is given up on: its `peak_memory_method` becomes `expired`,
it leaves the list of runs worth downloading, and the report shows it as `expired` rather than
as a missing number. Otherwise a run whose artifacts were deleted or missed would be asked for
on every sweep for the whole thirty-day window. Should the artifact turn up after all, the
join overwrites the marker with the real figures.

The **Collection** section of the report says how far behind the sweep is: runs read, artifacts
downloaded, artifacts still waiting on `main`, artifacts skipped because their run is on
another branch, and records given up on this sweep and in total. A backlog that grows from hour
to hour rather than draining is the signal that the caps are too tight.

When the budget runs out mid-sweep the report says so under **Collection** and covers less
than its window claims. That is deliberate: a partial report is worth having, and a scheduled
job that goes red because GitHub was busy trains everyone to ignore it.

The same holds for API errors. A transient one (HTTP 500, 502, 503 or 504, a refused or reset
connection, a timeout) is retried up to five attempts in all, with exponential backoff and
jitter (`GitHubApi.backoff_seconds`, waits of 1-2, 2-4, 4-8 and 8-16 s). A request that still
fails skips only what it was for: the jobs of one run, one artifact, or the rest of a listing.
**Collection** names every skipped part, and the sweep goes on with the rest. The next sweep
reads a skipped run again when it lies within its eight-hour overlap, which in an hourly sweep
it does. After ten failed requests the sweep stops
and is reported as partial (`UsageCollector.MAX_FAILED_REQUESTS`), so a GitHub outage does not
keep the job waiting through retries for most of an hour. The job exits 0 either way.

## Known limits

- The measurement starts at checkout, so the runner booting and the container image being
  pulled fall outside it. The gap shows up as the difference between the job duration the API
  reports and the wall time the probe reports.
- `memory.peak` cannot be reset cleanly across the probe's `start` and `report` steps. It is
  read-only before Linux 6.12, and since 6.12 a write resets the high-water mark only for the
  descriptor that wrote it, so a reset in `start` cannot affect the peak a new process reads
  in `report`. Every record therefore says `peak_was_reset: false` with a warning, and the
  peak is the cgroup's high-water mark since it was created, which may include what the runner
  agent or an earlier job was already using. The record also carries `baseline_memory_bytes`
  so the rise can still be read off.
- Where cgroup files are unreadable entirely, a 0.5 s sampler stands in. It measures the whole
  machine and misses shorter spikes, and every record says which method produced it —
  `peak_memory_method` — so sampled and exact numbers are never silently compared.
- The index lives in an artifact with a 7-day retention — 24 of them are written a day, and a
  week outlasts a weekend of failed runs. Losing it costs a cold start, not the history: the
  API still holds the runs, and the following sweeps fill the window back in.

## Dependency updates

`.github/dependabot.yml` points Dependabot at three things: the requirements, the third-party
actions the workflows call, and the `python` base image of `Dockerfile.test`.
On the Python side it can only raise a version that is written down, so it reaches the pinned
lines of `requirements.txt` — pandas, hplib, bslib, pyloadprofilegenerator, pyhumps, the `timezonefinder`
ceiling — and says nothing about the unpinned majority, which already resolve to the newest
release. The image is held at 3.12 by an `ignore` rule for major and minor updates, so the bot
proposes patch tags and leaves the Python floor to the owner; the two local composite actions
under `.github/actions/` are this repository's own and are not covered either. Everything is
grouped per ecosystem and scheduled weekly on Monday, so the result is one batch of pull
requests a week rather than a trickle of single bumps.
