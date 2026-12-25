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
3. **Ready.** When the panel's findings are settled, the label `review: panel` comes off.
   `python -m scripts.pr_stack next` then sets `ready to merge` if nothing else is missing. Only the owner merges.

## 2. Where the panel's findings are

**They are on jugit, not on GitHub.** Every pull request with the label is mirrored as a merge request of the private
GitLab project `iek-3/groups/urbanmodels/hisim-privat`, and the panel posts there. A pull request without a comment on
GitHub may have been reviewed hours ago.

The script `tools/pull_pr_review.py` of the `hisim-workflow` repository fetches them. It only reads. With that repository
checked out at `~/hisim-workflow`:

```bash
python3 -I ~/hisim-workflow/tools/pull_pr_review.py --pr 1623 --no-panel --out review-1623.md
```

- Its token (scope `read_api`) lies in `~/.jugit-hisim`. Nobody prints or commits it.
- Exit code 3, "no summary yet": the round has not finished. "No shadow merge request": it is not mirrored yet.
  `--wait 3600` asks again for up to an hour.
- `--no-dedupe` gives every reviewer's own wording, `--json` the raw data.
- The header names the **reviewed head**. If the pull request has moved since, check which findings still apply.

## 3. How findings are handled

- **A finding is unproven until it is shown on the code** or by a probe that was run: an input that gives a wrong
  result, a crash, or a text the code contradicts. Several reviewers saying the same proves nothing. In past rounds a
  quarter to a half of the findings held.
- **Rejected:** style changes the guidelines do not ask for, and guards for cases no caller produces.
- **Look for what the panel misses:** results that move without the text saying so, a text older than the last commit,
  and conflicts with what `main` merged meanwhile.
- **The owner decides** what changes behaviour or results. Each question states the situation, the measured effect,
  the options and a recommendation, so that it can be answered without the report. Small valid findings are fixed
  without asking.
- Fixes land as new commits on the branch (AGENTS.md, "Pull requests and merging"). Another round is asked for only
  after large new changes, not after fixes, a rebase or a golden update.
