# Spec: Seneschal, which runs the stack of pull requests with a mirror of GitHub, one deciding function and small jobs

Status: decided (owner, 2026-12-25) except for section 8, nothing is built. Owner: Noah Pflugradt.
Epic: hisim-ci-speed-60sv. Builds on: `scripts/pr_stack/`, whose rules stay as they are.

## 1. Problem

`python -m scripts.pr_stack follow` goes up a stack of about 55 pull requests: it merges each one into the next, starts the CI,
sends pull requests to the review panel and says which one can be merged. It grew command by command, and three things about its
form cause most of its faults:

- **Every step asks GitHub by itself.** Steps of one round can see different states. On 2026-12-25 a round took 24 requests before
  the questions about unreviewed pull requests were left out, and 8 after that.
- **Everything waits in one line.** Writing the translation map anew (one minute) or testing a merge (up to five minutes) holds up
  the labels and the next CI run.
- **The state of a pull request is nowhere written down.** It is worked out from labels, checks, commit messages and the memory of
  the running process, at several places and by slightly different rules. `CiRule` alone names 15 reasons to leave a pull request
  alone.

Faults that really happened, each repaired one at a time:

| What happened | What was missing |
|---|---|
| `ready to merge` was set although the review panel had not looked yet | one place that says what "ready" means |
| A stack was called green while one workflow still waited, or had never run | "no result" as a state of its own |
| A CI run was asked for again and again after GitHub had refused it | a memory of what was asked for |
| A cancelled run was taken for a failed one | "cancelled" as a state of its own |
| A pull request got a CI run between a merge and its preparation | the state "not prepared" |
| A merge was tested again although `main` held the same files | results that belong to the content |
| A person and the script pushed the same merge | a check of the branch right before the push |
| A CI run failed because the pull request between had not passed on the newest state from below | a look at the whole chain below before a run starts |

## 2. Decisions

**D1 — The script gets a mirror of GitHub, an explicit state machine and a view of its performance over the last 30 days** (owner,
2026-12-25). Consequence: section 4.

**D2 — The work starts when the merging of the present stack reaches the pull request of this spec** (owner, 2026-12-25). It is the
last one of the stack. Until then the rules are still used and repaired daily, and two programs that push to the same branches would get
in each other's way.

**D3 — It runs on the owner's computer in a tmux terminal, with a REST API for agents and a web page for the owner** (owner,
2026-12-25). Consequence: section 4.8. It no longer ends with the session of an agent.

**D4 — The tests stay as small as the program** (owner, 2026-12-25). There is not much complexity so far. No new package, no random
histories and no simulated GitHub until a fault gives a reason for them. Consequence: section 6.

**D5 — A change of text alone does not start hours of CI, a change of code always starts the CI it concerns** (owner, 2026-12-25).
The rule that does this for every kind of file is in section 4.6 and is a proposal.

**D6 — A Rust engine with plugins that are WebAssembly modules and can be changed without a restart** (owner, 2026-12-25). Consequence:
section 4.9.

**D7 — The program is called Seneschal, its command `seneschal`** (owner, 2026-12-25). A seneschal ran the household of a castle for
its lord: Seneschal keeps the stack in order, the owner merges. The name leaves room for more tasks than merging. Moving the review panel
into it may happen some day and is no part of this spec.

## 3. Terms

- **Mirror**: a local database with the last known state of GitHub and git.
- **Fact**: something GitHub or git says, for example "the head of #1632 is commit abc".
- **Note**: something only this program knows, for example "asked for a CI run on commit abc at 18:46".
- **Content**: the files of a commit, named by git's tree hash. Two commits with the same files have the same content.
- **Action**: one thing to do, for example "start the CI of #1640 on commit abc".

## 4. Design

```
 GitHub, git ──> mirror ──> state of each pull request ──> list of actions ──> jobs ──> GitHub, git
                   ^              (pure functions)                               │
                   └───────────────── notes: asked for, done, failed ────────────┘
```

### 4.1 The mirror

A SQLite file, which needs no server. One part of the program fills it and nothing else reads GitHub. Measured on
2026-12-25: the state of all 81 open pull requests, with labels, base, newest commit, content and CI runs, takes 4 requests, 7 seconds
and 4 of the 5,000 points GitHub allows per hour.

Facts can be thrown away and fetched again at any time. Notes cannot, so they are kept in tables of their own.

### 4.2 The states

Reviewing, the content and the CI of a pull request change independently of each other: the panel can read a pull request while its CI
runs. One list of states would need every combination. So there are three small machines:

| Machine | States |
|---|---|
| Review | `DRAFT`, `WAITS_FOR_REVIEW`, `WAITS_FOR_PANEL`, `REPORT_TO_JUDGE`, `REVIEWED` |
| Content | `NOT_PREPARED`, `BEHIND`, `CONFLICT`, `CURRENT` |
| CI of the content | `NO_RESULT`, `ASKED_FOR`, `RUNNING`, `CANCELLED`, `FAILED`, `PASSED` |

`NOT_PREPARED` means that the pull request was built on one that is merged by now. `BEHIND` means that the one below, or `main`, has
changes it lacks. A pull request is **ready to merge** exactly when it is `REVIEWED`, `CURRENT` and `PASSED` and targets `main`. That
is one line of code and the only place that says so.

**The state is worked out from the mirror at every look and never stored.** People push, relabel and merge at any time. A stored state
would then be wrong, and a program that trusts it does the wrong thing. What has to be remembered are notes: `ASKED_FOR` is "there is a
note for this content and GitHub shows no run yet".

Each machine is an `enum`, a pure function from facts and notes to the state, and a table of the changes that can happen with their
cause. A change that is not in the table is reported by name and stops the actions for this pull request until a person has looked.
The controllers of HiSim's components get the same form (hisim-component-physics-4g9.34).

### 4.3 The deciding function

A pure function takes the states of the whole stack and the number of free runners and returns the list of actions. It knows neither
GitHub nor git nor the clock; the time is an argument. The dry run prints this list, so it always shows what would really happen.

### 4.4 The jobs

Each action is one job. Jobs run side by side, but only one at a time for each branch. A job

- names the commit it was decided for and does nothing if the branch has moved since;
- can run twice without harm;
- writes a note before it starts and one with its result.

If the program is stopped in the middle, the next look sees a job without a result and works out from GitHub what became of it.

### 4.5 When it looks

Every 30 seconds, and at once after a job of its own. An event from GitHub may only cause an earlier look; nothing depends on it.
Events get lost: GitHub ran the hourly workflow `panel-labels` 3 times in the 17 hours up to 2026-12-25 17:00 UTC, and it starts no
workflow for a pull request with a conflict.

### 4.6 When a CI result still counts

One rule for every file: **a workflow runs again when a file has changed, since its last passed run, that the workflow can read.**
Which files those are is written down already, in `scripts/ci_changes.py`, by which every pull request skips workflows today. The
program asks the same list and keeps none of its own. An unknown file counts as read by everything. Examples:

| Changed since the last passed run | What runs again |
|---|---|
| `roadmap/*.md`, `README.md`, a todo | nothing |
| `system_docs/*.md` | only the tests, because some of them read these texts |
| a test file | the tests and the checks of the code, no golden runs |
| anything under `hisim/`, a price file | everything it concerns |

Inside a workflow Pants does the same for each single test: a test runs again only if a file it reads has changed.

So the same files give the same result, also after a squash merge, when the next pull request moves to `main`. A workflow that was
skipped counts as "not needed for these files" and never as passed. The commits marked to skip the CI are then no longer needed. The
status `CI of this content` still shows the result on GitHub.

### 4.7 How fast it was over the last 30 days

The mirror notes the time of every change of state and of every CI job, so the command `performance --days 30` can answer from the
database alone. It prints tables and writes one HTML page with a line per day. It shows:

- **Where a pull request waits**: the time in each state, from opened to merged, as the median and as the slowest tenth. This tells
  whether the CI, the review panel, the first review or the owner's merge is what the stack waits for.
- **What the CI costs**: runner minutes per tested content and per workflow, the wait for a free runner, how busy each of the six
  servers was, and the runs that were repeated, cancelled or failed.
- **How fast the program is**: the length of a look, the requests to GitHub, the length of each kind of job.

A number that got clearly worse is named by itself: the last 7 days against the 23 before, with the thresholds that
`RegressionRules` in `scripts/ci_usage_report.py` uses already.

The hourly workflow `ci-usage` stays the place for memory and processor time of single jobs. It keeps no history of its own and knows
nothing about pull requests, reviews or waiting; the page links to it.

Two limits. Changes of state are known only from the day the mirror starts, so the first full 30 days exist a month later. The CI jobs
before that can be fetched from GitHub, but one request per run is needed and there are more than 2,500 runs on a busy day, most of
them empty. So only runs longer than a minute are fetched, spread over some nights. Single records are kept for 90 days, and one line
per day for good.

### 4.8 The REST API and the web page

The engine serves both, in a tmux session named `seneschal`. They read the mirror and never ask GitHub, so looking at them often costs
nothing.

| Address | Answer |
|---|---|
| `GET /` | the web page: the stack in merge order with the three states, what runs now, what needs a person, the performance |
| `GET /api/stack` | every pull request with its states and since when it has them |
| `GET /api/next` | what can be merged now |
| `GET /api/problems?after=<number>&wait=<seconds>` | what needs a person; waits until there is something new, so an agent is woken |
| `GET /api/performance?days=30` | the numbers of section 4.7 |
| `POST /api/pause`, `/api/continue`, `/api/look` | stop starting jobs, go on, look now |

Nothing here can merge into `main`. The address is reachable from this computer only; another computer gets there through an ssh tunnel.
A `POST` needs a header of its own, so that a foreign web page open in the browser cannot send one.

### 4.9 The engine and its plugins

The engine is a Rust program and small. It holds what must never fail or change while it runs:

- the mirror and the notes (SQLite), the clock that starts a look, the list of running jobs, the REST API and the web server;
- the only access to GitHub, to git and to programs of this computer, as a short list of functions the plugins may call;
- the promises: nothing is pushed to `main`, no branch is overwritten, nothing is merged into `main`, one job at a time for a branch.
  A plugin cannot break them, because the functions it gets refuse such a call.

Everything that is a rule or a step is a plugin, a WebAssembly module in the folder `plugins/`:

| Plugin | What it gets | What it returns |
|---|---|---|
| `rules` | facts and notes of the stack, the time | the states of every pull request and the list of actions |
| one for each kind of job: `merge-below`, `start-ci`, `write-map`, `label`, `panel` | one action | its result, after calling the functions it may use |
| one for each view: `stack`, `performance` | the answer of a query to the mirror | the page or the JSON |

The review panel could later become one more kind of job. Its rounds take hours and run on other computers, so the result of a job may come
long after its start; the note of 4.4 with the start and the one with the result allow that already.

The three state machines and the deciding function are one plugin. They describe the same rules and change together; as four modules
they could be loaded in versions that do not fit each other.

**The interface** is one WIT file with a version. Modules are WebAssembly components, run by `wasmtime`. A module sees neither files nor
the network. It gets only the functions its line in `plugins.toml` allows: `rules` none at all, `label` only the one that sets a label.
A module that runs longer than its limit or uses more memory than allowed is stopped, and its job counts as failed.

**Changing a plugin without a restart:**

1. A new file appears in `plugins/`. The engine loads it beside the old one and checks the version of the interface.
2. It runs the module's own examples: files with facts and the expected answer, among them every fault of section 1.
3. If all fit, the next call goes to the new module. A job that is running ends with the old one.
4. If not, the old one stays and `/api/problems` says why. `POST /api/plugins/<name>/back` returns to the one before.

The page shows the version of every plugin and since when it is loaded, and each note names the version that wrote it. A change of the
engine itself needs a restart. That takes seconds and loses nothing, because all that has to be remembered is in the database.

## 5. What changes and what does not

- Results of HiSim, public interfaces, goldens: nothing.
- The rules in `system_docs/pull_request_reviews.md` stay, and so does that only the owner merges into `main`.
- The new program replaces `follow`, `next`, `ci` and `panel`. The commands about a review (`check`, `findings`, `settle`, `lenses`) stay
  in Python in this repository; they tell the engine through its API what they did.

## 6. Verification

- The three functions that work out a state, each with a table of facts and the expected state. The Rust compiler refuses a branch
  over an `enum` that forgets a member.
- The deciding function with one test for every fault of section 1: the facts that led to it and the right list of actions.
- One test per job that it does nothing when its branch has moved, and one per address of the API.
- The engine: a push to `main` is refused whatever a plugin asks for; a plugin with a wrong version, a failing example or an endless loop
  leaves the old one in place.
- For two days the new program runs beside the old one and only prints what it would do. Every difference is explained before the
  change-over.

A fault that gets through becomes a test. If the same kind of fault comes back, that is the reason for random histories (D4).

## 7. Measured results

None yet.

## 8. Open questions

- **Q1. Is section 4.6 the rule the owner wants?** (D5) Recommendation: yes, because it adds no list and no exception. Bead
  hisim-ci-speed-60sv.17 (`owner-decision`).
- **Q2. Where does the code live?** (a) In a repository of its own. A change of a rule then does not wait in the stack it is meant to
  move, and does not start the CI of HiSim. (b) In this repository beside `scripts/pr_stack`, where rules and guideline change in one pull
  request. Recommendation: (a). Bead hisim-ci-speed-60sv.17.
- **Q3. Do the plugins come at once or as the last step?** The engine can be built with the same interface, but with the plugins compiled
  in, and load them from files once the rules work. Recommendation: that order, because the first two steps then hold no WebAssembly that
  could be the cause of a fault. The interface is the same from the first day. Bead hisim-ci-speed-60sv.17.

## 9. Beads

Epic hisim-ci-speed-60sv.

| Bead | Content | PR |
|---|---|---|
| hisim-ci-speed-60sv.17 (P2) | The rebuild in five steps: the engine with the mirror, the API and a page that shows the stack; the plugin `rules`, running beside the old program without acting; the jobs and the change-over; loading and changing plugins from files; the performance page | – |
