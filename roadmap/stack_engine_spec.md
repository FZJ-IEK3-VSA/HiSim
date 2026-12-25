# Spec: the stack of pull requests is run by a mirror of GitHub, one deciding function and small jobs

Status: draft, nothing is built; the work starts once the present stack is merged. Owner: Noah Pflugradt.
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

## 2. Decisions

None yet. The owner proposed a mirror database with triggered jobs, an explicit state machine, rigorous tests and a view of
the performance over the last 30 days (2026-12-25). The design below works that out; section 8 lists what is to be decided.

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

A SQLite file, which needs no server and no new package. One part of the program fills it and nothing else reads GitHub. Measured on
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

Each machine is an `Enum`, a pure function from facts and notes to the state, and a table of the changes that can happen with their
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

### 4.6 CI results belong to the content

A passed run is noted for the content it tested. When a pull request moves to `main` after a squash merge and holds the same files, the
result is already there. The empty commits and merge commits marked to skip the CI are then no longer needed to keep results. The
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

## 5. What changes and what does not

- Results of HiSim, public interfaces, goldens: nothing.
- The rules in `system_docs/pull_request_reviews.md` stay, and so does that only the owner merges into `main`.
- The commands keep their names. New are `status`, which prints the three states of every pull request and since when it has
  them, and `performance`.

## 6. Verification

1. **Tables without gaps.** Every state is reachable, every state but the last ones has a way out, and mypy refuses a branch over an
   `Enum` that forgets a member.
2. **All small cases.** Two neighbouring pull requests have 120 × 120 = 14,400 combinations of states. The deciding function runs on
   every one, and each answer is held against the promises below.
3. **Every fault of section 1** as a test of its own: the facts that led to it and the right list of actions.
4. **Random histories.** A simulated GitHub with a small stack receives thousands of random events in random order: pushes, merges,
   labels taken off by hand, cancelled runs, refused requests, lost answers, a stop in the middle of a job. A failing history is
   cut down to the shortest one that still fails.
5. **Real histories.** The mirror keeps its changes for 90 days. The old and the new program get the same history, and every
   difference between their actions is explained before the change-over.

The promises that hold in every test:

- Nothing is ever pushed to `main`, and no branch is overwritten.
- `ready to merge` stands only on a pull request that is `REVIEWED`, `CURRENT` and `PASSED`.
- The CI is never asked for twice for one content, except once after a cancelled run.
- No more CI runs are started than the limit allows.
- After all actions are carried out and nothing else happens, the next list is empty.
- When events stop and every CI passes, every reviewed pull request ends as `CURRENT` and `PASSED`: nothing hangs for ever.

## 7. Measured results

None yet.

## 8. Open questions

All in bead hisim-ci-speed-60sv.17.

- **Q1. Does it start after the present stack, or now?** Recommendation: after it. The rules are being used and repaired daily, and a
  second program that pushes to the same branches would get in the way.
- **Q2. Where does it run?** Today it lives in the session of an agent and ends with it. (a) As a service on the same computer, which
  goes on without a session. (b) On one of the CI servers, which also works while that computer is off, but needs a login to GitHub
  there. Recommendation: (a) first; nothing in the design depends on the place.
- **Q3. Which tool makes the random histories?** The package `hypothesis` does it and shortens a failing history by itself; it would
  be a new package for tests only. The alternative is about a hundred lines of our own without the shortening. Recommendation:
  `hypothesis`.
- **Q4. What does "the same content" mean for the CI?** The path filters of the workflows look at the changes against the base, not
  only at the files. Recommendation: a result counts for the content and the workflow, and a workflow that was skipped by its filter
  never counts as passed for another base.

## 9. Beads

Epic hisim-ci-speed-60sv.

| Bead | Content | PR |
|---|---|---|
| hisim-ci-speed-60sv.17 (P2) | The rebuild in four pull requests: the mirror with `status`; `performance`; states and deciding function, running beside the old program without acting; the jobs and the change-over | – |
