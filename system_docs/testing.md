# Testing HiSim

How HiSim is tested: which marker a test carries, how long a `base` test may take, what a test must prove, how
fixtures and configuration are written, and what to run before a change counts as done. It applies to people and
agents alike, and reviews check it. Code style, including the docstrings of tests, is `system_docs/coding_style.md`.

## 1. What a change must pass

Before a change counts as done, on the files it touches:

1. **The checks of `system_docs/coding_style.md` §8**: ruff, prospector, pylint with `pylintrc-critical-only`, the three
   mypy runs and `semgrep --config .semgrep/ --error hisim/`.
2. **The targeted tests**: the test files of the changed modules, plus every test file that imports them
   (`grep -rl <module> tests/`), with `pytest <files> -n 8 -q`. Once before pushing, the `base` set:
   `pytest -m base -n 32 -q`, and `pytest -m renovisor_probes -q` when the change touches `hisim/renovisor/`.
3. **The golden gate**, when the change can move simulation results: `python scripts/golden_check.py` on the
   affected pairs (`--pairs setup:param`), at both step lengths when the change touches code that acts only above
   600 s, such as the part-load rules or a start-of-step node (`household_gas_building_sizer:one_week_900s`; the
   parameter sets are listed in `golden_references/README.md`). A golden reference is blessed only through the CI
   workflow `golden-update.yml`; `scripts/golden_update.py` may run locally to inspect what a bless would write, and
   what it writes locally is never committed. A change that moves results says so in its PR description, with the KPI
   deltas (`system_docs/results_and_interfaces.md`).

The full suite (`pytest` without `-m`) is for CI. Locally, the slow markers run only for the test files a change
touches.

## 2. Markers: which one a test carries

Every marker is declared in `pytest.ini`, and `--strict-markers` refuses an undeclared one. Each job of
`.github/workflows/tests.yml` runs one job marker, except the catch-all `pytest (others)`, which runs every test that
carries none of the other jobs' markers. That workflow runs on `main` every night, and for a pull request only when it
comes from a fork. The tests of every other pull request run in `tests (pants)`, whichever job marker they carry. It
always runs in full: what the change cannot affect comes from the cache. The other workflows start only what the changed
paths can affect (`scripts/ci_changes.py`), so a pull request that changes only metadata (root or roadmap Markdown
other than `roadmap/templates/component_record_template.md`, `.github` Markdown, or beads) runs no simulation and no
linter; `roadmap/templates/component_record_template.md` and `hisim/**/RECORD_*.md` run tests and static quality
checks without goldens, RenoVisor or Sphinx docs, and `docs/**` starts the Sphinx build. `.gitlab-ci.yml`
runs the same markers on demand only, one job per marker and none split, and has no `renovisor_probes` job: its
`pytest-others` takes those tests.

| Marker | What belongs there | CI job |
|---|---|---|
| `base` | Unit-scale tests: a pure function, a component stepped by hand, a config check, a file format. No full simulation of a system setup; a few seconds at most (§3). | `pytest (base)`, 4 workers |
| `extendedbase`, `extendedbase2` | Tests that run a full simulation: a setup, an energy-system file, a twin. `extendedbase` runs two processes per job, each under 8 GB; `extendedbase2` holds the tests of which one needs most of a 16 GB runner, and runs them serially. | `pytest (extendedbase-1)` to `-3`, `pytest (extendedbase2-1)` and `-2` |
| `system_setups` | Tests that run one of the demonstration houses of `energy_systems/` end to end (`tests/test_system_setups_*.py`). Nothing else. | `pytest (system-setups)` |
| `buildingtest` | The systematic sweeps of the building component. | `pytest (buildingtest)` |
| `assemblies` | Every test under `tests/assemblies/` except the nightly tier. `tests/assemblies/conftest.py` adds it and refuses `base`, `extendedbase` and `extendedbase2` there; never written by hand. Needs a household of the LoadProfileGenerator (below). | `pytest (assemblies)` |
| `nightly` | The Latin hypercube tier of the assembly test contracts, their `monotone` sweeps except one per entry, which runs in `assemblies` and goes on to the next starting point only while the KPI does not move, and the heat pump's full-year defrost season test (`tests/test_heat_pump_defrost_season.py`, a 60 s and a 900 s year). | `assemblies nightly tier` in `assemblies-nightly.yml`, daily at 02:00 UTC |
| `renovisor_probes` | The RenoVisor tests that read the capability document, translation map or path-verification report (the session fixtures of `tests/renovisor/conftest.py`, which translate the whole probe set once through one `ArtefactCache`, about 250 s measured). `tests/renovisor/conftest.py` refuses such a test without this marker or with `base`. | `pytest (renovisor-probes)`, one process |
| `postprocessingoptions` | One named test per `PostProcessingOptions` value. | `pytest (postprocessingoptions)` |
| `local_lpg` | The one test that computes a household with the local LoadProfileGenerator, `tests/test_lpg_local_smoke.py`; about two minutes and 5 GB of disk. The session refuses a second test with this marker. | `pytest (local-lpg)`, `repository tests` |
| `mpc` | Model-predictive-control system tests. | `pytest (others)`; no test carries it today |
| `upstream_history` | Tests that need the unsquashed upstream history of `golden_references/`; carried instead of `base`. | `pytest (others)`, whose checkout fetches the full history |
| `verification` | The building-model verification suite under `tests/verification/`: full-year runs of the ANSI/ASHRAE 140 cases at three step lengths, compared with reference ranges that stay outside the repository. Each test skips unless `HISIM_VERIFICATION_DATA` names that private folder. The unit tests of the suite's own helpers (schema, parameter derivation, aggregation) carry the base marker instead. | `pytest (others)`, where every test skips: the data is private; the suite runs where the folder is mounted |
| `golden_year` | One full-year golden KPI regression check per file under `tests/golden_year/` (60 s and 900 s, `python` and `composed` modes), matching the matrix of `golden-year.yml` so Pants can parallelize, dependency-track, and cache each run individually. The coverage guard (`tests/golden_year/test_golden_year_coverage.py`) carries `base` instead. | `golden-year.yml` / `tests (pants)` |
| `golden_week` | One weekly golden KPI regression check per file under `tests/golden_week/` (January, July, and October weeks at 60 s and 900 s), matching the matrix of `golden-check.yml` so Pants can parallelize, dependency-track, and cache each run individually. The coverage guard (`tests/golden_week/test_golden_week_coverage.py`) carries `base` instead. | `golden-check.yml` / `tests (pants)` |

Three markers select a group inside a job and are carried beside a job marker: `worked_examples` (the cost
module's hand-computed examples, inside `base`), `xdist_group` (pytest-xdist's grouping) and `criterion`.

The `criterion` marker ties a test to an acceptance criterion of a component record
(`roadmap/templates/component_record_template.md`): `@pytest.mark.criterion("<key>/<two-to-four-words>")` on
a test or class, or in a module's `pytestmark`, where the slug is the record's component key and two to four
lowercase hyphenated words. A test may carry several criteria. `python scripts/check_criteria.py` runs in CI and
as a `base` test and checks both directions: every slug on a test is in a record, and every `covered` criterion
has a test, while a `missing` or `disputed` criterion has none; `--list <key>` prints a record's criteria with
the tests carrying each slug. The test's name and docstring still state the rule in words.

Rules:

- **A test carries exactly one job marker of the table.** A test with none runs only in the catch-all
  `pytest (others)` job and is missed by `pytest -m base`; a test with two can run in two jobs. A hook enforces it:
  `tests/job_markers.py`, registered by `tests/conftest.py`, fails the collection of every run, `-m base`
  included, naming each test that carries none or more than one, after `tests/assemblies/conftest.py` has added
  its marker. Its list `JobMarkers.NAMES` is this table; `tests/test_job_markers.py` keeps the two equal, keeps
  every marker of `pytest.ini` a job marker or one of the group markers (`JobMarkers.GROUP_NAMES`), and keeps
  the `marker:` of each `tests.yml` job, and the markers `pytest (others)` excludes, in step with the table's CI
  job column. So a new job marker goes into the table, `pytest.ini`, that list and `tests.yml` together.
  Under pytest-xdist (`-n`, which most `tests.yml` jobs use) a collection guard's refusal loses its message: the
  worker that raised it dies, and the run ends with `INTERNALERROR> RuntimeError: Unexpectedly no active workers
  available` (exit 3) without naming a test. This holds for this hook and for the assemblies and probe guards
  (`AssemblyTier`, `ProbeTier`). That error during collection means a guard refused; run the same selection
  without `-n` to see which tests and why (owner decision 2026-10-16, hisim-x7dq).
- **A test that reads the repository itself carries the tag `repo_lint` in its BUILD file.** Pants runs a test in a
  sandbox with its declared files only, without `.git` and without linters, so a test that scans all files, asks git or
  runs mypy cannot run there. The job `repository tests` of `tests (pants)` runs these files with plain pytest;
  `scripts/ci_repository_tests.py` reads from the BUILD files which ones they are.
  Without the tag, a test that lists a folder stays green in Pants and checks only the files it happens to get there.
  Two tests of the LoadProfileGenerator carry the tag too (`tests/test_lpg_local_smoke.py`,
  `tests/test_lpg_households_of_the_service.py`): one needs the program of the job's image, the other asks the real
  service, and a result from Pants' cache would prove nothing about either.
- **Every run of `tests (pants)` proves that all tests ran**, the weekly and full-year golden runs included. Its last job
  `closing checks` (`scripts/ci_all_tests_ran.py`) compares pytest's list of all tests with the reports of the jobs, which
  Pants writes for cached results too. It fails for a test that is in no report, and for one that skipped itself unless the script
  names the file and the reason. Not in the list are the tests marked `nightly` and `verification`.
- **`system_setups` is only for the demonstration houses.** Any other test that runs an energy-system file or a rig
  of a few components is `extendedbase` or `extendedbase2`. Some older modules carry `system_setups` for other
  runs (for example `tests/test_water_storage_temperature_check.py`, which runs an energy-system file, and
  `tests/test_example_component.py`, which steps one component by hand); they move when next touched.
- **Memory decides between `extendedbase` and `extendedbase2`, not wall time.** A test that runs beside a second
  process in under 8 GB is `extendedbase`; one that needs most of a 16 GB runner is `extendedbase2` (the comments
  of the matrix in `tests.yml` give each job's peak). CI splits each marker over its jobs by the committed weights
  of `tests/ci_durations.json` (`tests/ci_split.py`, `--ci-group`), so a new test needs no balancing by hand: a
  module the weights do not name yet gets their default until they are refreshed from the jobs' uploads.

### LoadProfileGenerator households

A test that needs a computed household gets it from the inputs cache, or, when it is not there, from the backend's
pylpg service. `tests/lpg_session.py` sets this for the whole session
(`roadmap/preparation_phase_spec.md` §4.7):

- **No test names the source.** A test that names `LOCAL_PYLPG` and reaches the real generator fails with
  `LocalComputationRefusedError`. Tests that replace the generator by a stand-in do name it.
- **One test computes a household locally**, the one marked `local_lpg`. Its series have a pinned hash
  (`tests/lpg/real_households.py`). `tests/test_lpg_households_of_the_service.py` downloads two households from the
  service into an empty cache, compares them with each other and the first with the same hash, so a difference between
  the two generators shows in CI.
- **Without a key** in `RENOVISOR_LPG_KEY`, a test whose household is not cached is skipped, and the reason says so.
  To run it, set the key, or compute the household once on your machine, which puts it into `.hisim-cache`:
  `hisim energy-system run <energy-system file> <simulation parameters>`. A cached household is used whoever
  computed it.
- **In CI** the key is a repository secret, and `--lpg-key-required` turns the skip into a failure. GitHub gives no
  secrets to a pull request from a fork or from Dependabot. There a warning says so, such tests are skipped, and a
  golden job whose household is not cached fails and names the missing key.
- **When the service cannot be reached**, a test whose household is not cached fails after the client's repeats. It is
  neither skipped nor computed locally.
- **A workflow run fails when more than 5 households were computed anew for it**, 10 in the nightly ones. The job
  `lpg-profile-cap`, in `tests (pants)` the job `closing checks`, adds up what the jobs report and names each household, the
  jobs and, where it ran in one, the test.
  The limit is a one-time alarm and prevents no computation: if a change is meant to alter more, run the workflow again.
  The service keeps what it computed, so the next run has nothing new and is green.

- **Pants** follows the same rules. It keeps a test's environment beside the cached result, so the key lies readable in the
  shared Pants cache; that is accepted, because the key only allows asking for household profiles.

How the workflows do this is in `.github/actions/lpg-households/action.yml`.

## 3. The runtime budget of `base`

`base` is the edit loop: about 9,200 tests in about 250 modules (October 2026) that every agent and contributor
runs many times a day.

- **One `base` test takes a few seconds at most** (`pytest.ini`). Anything longer, and anything that runs a full
  simulation, is `extendedbase` or `extendedbase2`.
- **Expensive setup is built once.** A fixture that builds something costly -- a translated energy system, a
  capability document, a simulated week -- has `scope="module"` or `scope="session"` and is not rebuilt per test.
  The RenoVisor capability document, translation map and path-verification report now come from one
  session-scoped probe pass (about 250 s measured), not a build per module.
- **Measure before adding.** `pytest <file> --durations=10` shows the slowest tests of a module; CI prints the
  slowest of every job, 20 by default and 40 in `pytest (postprocessingoptions)` (`durations` in `tests.yml`). A
  new test that shows up there is moved or made faster in the same pull request.
- **Simulate the shortest period that shows the effect**: a day or a week, not a year, unless the test is about the
  year.

## 4. What a test must prove

- **Every bug fix comes with a regression test that fails without the fix.** Write the test first, see it fail on
  the unfixed code, then fix. Before pushing, check once more: revert the fix, keep the test, run the test, see it
  fail, restore the fix. Revert every file of the fix, also those outside `hisim/` (an energy-system file, a setup,
  input data), and make sure the revert took effect. An uncommitted fix is stashed with
  `git stash push --include-untracked -- <its files>`, which must report that it saved them, and comes back with
  `git stash pop`. A committed one is reverted with `git checkout <the commit before it> -- <its files>`, deleting
  a file it added, and comes back with `git checkout HEAD -- <its files>`. A test that passes on the unfixed code
  proves nothing; the review of #880 found such a test.
- **A test asserts the behaviour, not that the code ran.** Compare with an expected value obtained independently
  -- by hand, from a physical law, from a datasheet -- not with the value the code under test produced. "The run
  finished" and "the output is not `None`" check the wiring, not the result.
- **A test can fail.** No assertion inside a loop over a collection that may be empty, no `try`/`except` around the
  assertion, no tolerance so wide that any plausible value passes. Where a loop is unavoidable, assert first that
  it ran (`assert len(rows) == 8760`).
- **Tolerances are stated and justified.** `pytest.approx` gets an explicit `rel` or `abs`, and a comment says why
  that tolerance: an exact integration gets `1e-9`; a coarse-step model compared with the 60 s reference gets 1 %
  unless its spec states and justifies another (`system_docs/modelling_guide.md` §3).
- **A test's docstring names the failure it catches** (`coding_style.md` §6): what would be wrong in the code if
  this test failed.
- **Pure functions are tested directly**, edge cases and invalid input included, without building a simulation;
  system tests only check the wiring (`coding_style.md` §1 and §2, rule 8). A controller's state machine gets one
  test per transition (`coding_style.md` §3, "Testing state machines").
- **Tests are deterministic and independent** of each other and of their order: seeded random numbers, no network
  in `base`, no reliance on another test's files or cache entries. CI runs them under pytest-xdist with
  `--dist loadfile`, or `loadgroup` where a job says so: the tests of one module share a worker (under
  `loadgroup`, a test that declares an `xdist_group` goes with its group instead), the modules run in any order.

## 5. Fixtures, configuration and files

- **Explicit configuration over monkeypatching.** Configure the code under test through its config, its
  constructor arguments or a small test helper. Monkeypatching is the last resort, used only when the alternative
  would be substantially more fragile or invasive, and never in a shared fixture. Why: a monkeypatch tests code
  that does not run in production, and a patch in a shared fixture changes every test that uses it. Example: a
  test that needs a short run builds `SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)`
  instead of patching the time range. A test that must set an environment variable uses `monkeypatch.setenv`,
  which pytest undoes after the test.
- **Shared helpers live in `tests/`**: `tests/functions_for_testing.py` (configs, sizing contexts),
  the rigs `tests/part_load_rigs.py` and `tests/idealized_heater_rig.py`. Search them before writing a new helper (`coding_style.md` §1, DRY).
- **Files go to `tmp_path` or the result directory.** The autouse fixture `guard_against_stray_files` in
  `tests/conftest.py` fails a module that leaves a file git would track anywhere else. The `HISIM_CACHE_*`
  variables (the retired `HISIM_CACHE_DIR` and `HISIM_CACHE_SHARED_DIR` included) are cleared for every test by
  `_isolate_cache_environment`; a test that needs one sets it itself.
- **A stale cache fakes failures.** Tests use the checkout's `.hisim-cache`, which may hold entries written by another branch. When a
  test fails for a reason the change does not explain, rerun it in a clean worktree before calling the failure
  pre-existing.

## 6. Test only what changed

- **In a fix loop, run the targeted test files**, not the full suite and not `base` after every edit. The `base`
  set runs once before pushing (§1).
- **The full suite, the slow markers and whole simulations are not run "to be safe".** They take long and need
  much memory; CI runs them for every pull request against `main`.
- **A pull request's Result section lists the tests that ran** (`coding_style.md` §10), so a reviewer knows what
  did not run.
