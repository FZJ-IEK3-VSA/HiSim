# Pull request reviews

How a pull request is reviewed before it is merged, where the review panel's findings are, and how they are handled.
It applies to people and agents alike.

## 1. The order

1. **A first review**, by a person or an agent that did not write the change. It checks the code against the guidelines
   in this folder. Its findings are fixed, then the pull request gets the label `reviewed: <who>`, for example
   `reviewed: opus`. Why: the panel takes one to two hours per round and should not spend them on faults a quick
   review finds.
2. **The review panel**, only for a pull request that needs it: more than 100 changed lines of Python in `hisim/`, or
   changed golden references. `python -m scripts.pr_stack panel --all-open` sets the label `review: panel`; a person
   can set it on any other pull request.
3. **Ready.** When the panel's findings are handled, `python -m scripts.pr_stack settle` records the verdicts and takes
   the label `review: panel` off. `python -m scripts.pr_stack next` then sets `ready to merge` if nothing else is missing. Only the owner merges.

## 2. Where the panel's findings are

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

## 3. How findings are handled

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
- Fixes land as new commits on the branch (AGENTS.md, "Pull requests and merging"). Another round is asked for only
  after large new changes, not after fixes, a rebase or a golden update.

## 4. Which lenses are worth their time

The panel looks through 19 lenses, for example `wiring` or `duplication`. `settle` ends a round and adds the verdicts to
the table `~/hisim-reviews/lenses.csv`:

```bash
python -m scripts.pr_stack settle --pr 1623 --acted 3 7   # findings 3 and 7 led to a change; nothing after --acted if none did
python -m scripts.pr_stack lenses                         # per lens: findings, verdicts, useful ones, those only it found
```

`settle` refuses while a finding has no verdict. Why: the label comes off only through the table, so no round is
forgotten. The label is never taken off by hand. A lens is dropped on the numbers of this table, not on one bad round,
and only by the owner.
