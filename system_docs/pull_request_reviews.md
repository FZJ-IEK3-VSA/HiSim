# Pull request reviews

How a pull request is reviewed before it is merged, where the review panel's findings are, and how they are handled.
It applies to people and agents alike.

## 1. The order

1. **A first review** (section 2), by a person or an agent that did not write the change. Its findings are fixed, then the pull request gets the label `reviewed: <who>`, for example
   `reviewed: opus`. Why: the panel takes one to two hours per round and should not spend them on faults a quick
   review finds.
2. **The review panel**, only for a pull request that needs it: more than 100 changed lines of Python in `hisim/`, not
   counting deleted files, or changed golden references. `python -m scripts.pr_stack follow --wait` sets the label `review: panel` within half a minute after
   the first review, a workflow does it now and then while no `follow` runs, and `panel --all-open` at once. A person
   can set it on any other pull request, for example on one that changes what CI tests.
3. **The CI.** The pull request that targets `main` gets it from GitHub. The others get it from
   `python -m scripts.pr_stack ci`, which starts the lowest pull request that is reviewed, is through with the panel and
   changes code. It does so only when runners are free and no job of the repository waits for one: a pull request has more
   jobs than there are runners, so an earlier start only delays those below. One whose CI failed holds those above it, since
   they contain the same fault. `ci --dry-run` shows for each stack, in merge order, which run starts when and why each
   other pull request gets none.

   Before a run the pull request below is merged in, so that the CI tests what `main` will hold. While runners are free, the script goes
   up the whole stack this way, up to the first pull request that is not reviewed or whose CI failed. Above that one, only a pull request that changes
   the program and never had a CI gets one. When a new commit below touches a file one of them
   changes itself, its CI runs again; a change of texts or beads does not count. Otherwise only the two Pants workflows run,
   if they have not run on it yet: they must succeed before a merge as well. After the merge the next one holds the same
   files, so it needs no other run, and a run that is not finished yet goes on and counts. Its last commit then says
   `[skip ci]`, and the status `CI of this content` links to the run that tested it.

   Special cases:
   - A pull request to `main` gets `main` merged in, and its CI runs again, when both changed the same file. The label
     `ready to merge` waits for that.
   - One that was built on a merged pull request waits until `follow` has prepared it. GitHub lets it target `main` at once,
     but a plain merge of `main` could bring back lines the merged one had taken out.
   - One whose CI failed is tested once more when the one below it changed the program and succeeded: that may have been the
     correction.
   - A cancelled run is started a second time. When it is cancelled again, or GitHub refuses the start, a person has to look.
   - A conflict only in the generated `roadmap/renovisor/translation_map.html` needs nobody: the script writes the page anew from the
     merged files, which takes about a minute, and the CI runs on it. With a second file in conflict a person settles both.
   - Nothing is ever pushed to `main` or to a fork.
   - A title or text with a marker like `[skip ci]` blocks the label: a squash merge takes the text over, and `main` would
     get no CI.

   `follow --wait` looks at the labels every 30 seconds and for room in the CI every minute; writing the page or testing a merge delays a look by some minutes. A failed CI, a conflict, a run that
   did not start or was cancelled twice, and a finished report of the panel are printed with `needs_a_person`; an agent that watches the output is woken by it. It looks only while
   there is room for another CI run, so a failure may be named some minutes late. After each merge it prepares the next pull request, and before the push
   it runs the test files both sides changed.
4. **Ready.** When the panel's findings are handled, `python -m scripts.pr_stack settle` records the verdicts and takes
   the label `review: panel` off and sets `reviewed: panel`. `python -m scripts.pr_stack next` then sets `ready to merge` if nothing else is missing. Only the owner merges.

## 2. The first review

1. **Read the pull request text, then the change, then the callers of what changed.** Does the code do what the text says, and
   nothing else? In a stack, look whether a later pull request already changes the same place.
2. **Check the code against the guidelines:** `coding_style.md` for all code, `component_design_principles.md` and
   `modelling_guide.md` for components, AGENTS.md for texts and beads.
3. **Compare every text with what the code does now:** labels and notes in the result files, documents, docstrings, and the
   figures in the pull request text. Example: the price of basement insulation was moved to the basement's walls, and the
   result still called their 283 m² "Floor, area".
4. **Put faults into the code on purpose**, one at a time and in a worktree of its own, and run the tests of the change.
   Turn a condition around, leave out a term, use the wrong year. A fault that no test notices needs a test.
5. **Run the case the change is for** and compare the result with the figures in the text, before and after.
6. **Run `python -m scripts.pr_stack check --pr <number>`** before a fix is pushed.
7. **Say what was not checked, and who reviewed what.** A fix made during the review has not been reviewed by anybody else.

Findings are handled as in section 4. The label `reviewed: <who>` comes after the fixes.

## 3. Where the panel's findings are

**They are on jugit, not on GitHub.** Every pull request with the label is mirrored as a merge request of the private
GitLab project `iek-3/groups/urbanmodels/hisim-privat`, and the panel posts there. A pull request without a comment on
GitHub may have been reviewed hours ago.

```bash
python -m scripts.pr_stack findings          # every pull request with the label: is there a report, and what comes next
python -m scripts.pr_stack findings --wait   # returns when there is a report nobody has judged
```

- It writes the reports to `~/hisim-reviews`, outside the repository, because the panel's project is private.
- It calls `tools/pull_pr_review.py` of the `hisim-workflow` repository, checked out at `~/hisim-workflow`. That script only
  reads. Its token (scope `read_api`) lies in `~/.jugit-hisim`; nobody prints or commits it. Run by hand, `--no-dedupe`
  gives every reviewer's own wording and `--json` the raw data.
- `reviewed_an_older_version` means the pull request has moved since. Check which findings still apply.

## 4. How findings are handled

- **A finding is unproven until it is shown on the code** or by a probe that was run: an input that gives a wrong
  result, a crash, or a text the code contradicts. Several reviewers saying the same proves nothing. In past rounds a
  quarter to a half of the findings held.
- **Every finding gets a verdict** in the file that `findings` names, a CSV with the columns `finding,verdict,value,reason`.
  The verdict is `valid`, `partly`, `invalid` or `answered`; the value for the pull request is `before-merge`,
  `small-fix`, `decision` or `none`. Findings are numbered in the order of the report.
- **Rejected:** style changes the guidelines do not ask for, and guards for cases no caller produces.
- **Look for what the panel misses:** results that move without the text saying so, a text older than the last commit,
  and conflicts with what `main` merged meanwhile.
- **The owner decides** what changes behaviour or results. Each question states the situation, the measured effect,
  the options and a recommendation, so that it can be answered without the report. Small valid findings are fixed
  without asking.
- Fixes land as new commits on the branch (AGENTS.md, "Pull requests and merging"). The panel gets a second
  round only after large new changes: `settle` marks the version it saw, and `panel` sets `review: panel` again when the
  branch's own commits since then change more than 100 lines of Python in `hisim/`, or more than 30 and golden references
  too. Small fixes, tests, texts, merges and a golden update alone need none. After two rounds the script asks for no other, since
  each round's fixes would ask for the next; a person can still set the label. Until the panel is done `next` does not call the pull
  request ready.

## 5. Which lenses are worth their time

The panel looks through 19 lenses, for example `wiring` or `duplication`. `settle` ends a round and adds the verdicts to
the table `~/hisim-reviews/lenses.csv`:

```bash
python -m scripts.pr_stack settle --pr 1623 --acted 3 7   # findings 3 and 7 led to a change; nothing after --acted if none did
python -m scripts.pr_stack lenses                         # per lens: findings, verdicts, useful ones, those only it found
```

`settle` refuses while a finding has no verdict. Why: the label comes off only through the table, so no round is
forgotten. The label is not taken off by hand to skip a first round. A lens is dropped on the numbers of this table, not on one bad round,
and only by the owner.
