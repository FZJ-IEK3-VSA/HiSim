# Pull request reviews

How a pull request is reviewed before it is merged, where the review panel's findings are, and how they are handled.
It applies to people and agents alike.

The program **Seneschal** carries out the rules for the stack: it merges each pull request into the next one, starts the CI,
sets the labels and names what needs a person. It is the repository `seneschal` in the group `urbanmodels` on jugit, whose
`docs/spec.md` states every rule in full. It runs once, on a computer of the owner, with a web page and an API in the
owner's network. Its commands (`seneschal --help`, in `target/release/` of its repository) ask that program and work only on
that computer; elsewhere there is the web page. Those that change something, and `findings <number>` and `log`, need its admin key.

## 1. The order

1. **A first review** (section 2), by a person or an agent that did not write the change. Its findings are fixed, then the pull request gets the label `reviewed: <who>`, for example
   `reviewed: opus`. Why: the panel takes one to two hours per round and should not spend them on faults a quick
   review finds.
2. **The review panel**, only for a pull request that needs it: more than 50 changed lines of Python in `hisim/`, not
   counting deleted files, or changed golden references. Seneschal sets the label `review: panel` within a minute after
   the first review. A person can set it on any other pull request, for example on one that changes what CI tests.
3. **The CI.** The pull request that targets `main` gets it from GitHub. The others get it from
   Seneschal, which starts the lowest pull request that is reviewed, is through with the panel and
   changes code. It starts the next one while fewer than about two whole CIs (80 jobs) wait for the runners, so that no
   runner stands idle between two. One whose CI failed holds those above it, since
   they contain the same fault. `seneschal status` and the main page show for each stack, in merge order, what happens next
   and why a pull request gets no run.

   Before a run the pull request below is merged in, so that the CI tests what `main` will hold. Seneschal goes
   up the whole stack this way, up to the first pull request that is not reviewed or whose CI failed. Above that one, only a pull request that changes
   the program and never had a CI gets one. A workflow runs again when a file it reads has changed and no run has tested that
   content, also when the change comes from below; a change of texts or beads does not count (`docs/spec.md`, section 4.6). After the merge the next one holds the same
   files, so it needs no other run, and a run that is not finished yet goes on and counts. Its last commit then says
   `[skip ci]`, and the status `CI of this content` links to the run that tested it.

   Special cases:
   - A pull request to `main` gets `main` merged in when both changed the same file. The label `ready to merge` waits for
     that, and for the CI where a workflow has to run again.
   - After a merge of the one below, Seneschal runs the test files both sides changed before it pushes. When they fail, a
     person has to look.
   - One that was built on a merged pull request waits until Seneschal has prepared it. GitHub lets it target `main` at once,
     but a plain merge of `main` could bring back lines the merged one had taken out.
   - One whose CI failed is tested once more when the one below it changed the program and succeeded: that may have been the
     correction.
   - A cancelled run is started a second time. When it is cancelled again, or GitHub refuses the start, a person has to look.
   - A conflict in `.beads/issues.jsonl`, `tests/BUILD`, `.github/file_size_allowlist.txt` or the generated
     `roadmap/renovisor/translation_map.html` needs nobody: Seneschal joins the first two entry by entry and writes the others
     anew. A person settles it when both sides changed the same entry in different ways, or when another file is in conflict.
   - While new reference results wait to be merged into a pull request (section 4a), neither it nor one above it gets a CI: the
     comparison with the old ones can only fail.
   - A pull request somebody works on is held (`seneschal hold <number> --reason …`): nothing is pushed to it and no CI starts
     until `release` or the end of the time.
   - Nothing is ever pushed to `main` or to a fork.
   - A title or text with a marker like `[skip ci]` blocks the label: a squash merge takes the text over, and `main` would
     get no CI.

   A failed CI, a conflict, a run that did not start or was cancelled twice, and a finished report of the panel stand on the
   main page and in `seneschal problems`. With `--after <highest number seen> --wait <seconds>` it returns as soon as there is a
   new one, which wakes an agent that waits for it.
4. **Ready.** When the panel's findings are handled, `seneschal settle` records the verdicts and
   sets `reviewed: panel`. The label `review: panel` is gone before that: Seneschal takes it off when the round has begun, so
   that a later push starts no second one. Seneschal then sets `ready to merge` if nothing else is missing. Only the owner merges.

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
6. **Run `python -m scripts.check_branch --pr <number>`** before a fix is pushed.
7. **Say what was not checked, and who reviewed what.** A fix made during the review has not been reviewed by anybody else.

Findings are handled as in section 4. The label `reviewed: <who>` comes after the fixes.

## 3. Where the panel's findings are

**They are on jugit, not on GitHub.** Every pull request with the label is mirrored as a merge request of the private
GitLab project `iek-3/groups/urbanmodels/hisim-privat`, and the panel posts there. A pull request without a comment on
GitHub may have been reviewed hours ago.

```bash
seneschal findings          # how each pull request stands with the panel
seneschal findings 1623     # what the panel found on this one, numbered
```

- Seneschal fetches the reports. They lie in the folder its settings name, outside the repository, because the panel's
  project is private: nothing of them is quoted on GitHub.
- **Only a report without repetitions is judged.** The panel first posts what every lens found, and later the list in which the
  same fault stands once; its header has the line `- **Dedupe:** …`. Seneschal waits for it. Only when the panel writes no second list within ten
  minutes after the round does it take the first one, and then the owner is asked before anybody judges it. The
  first list costs about a third more work for the same faults, so nobody judges it or builds a report from it.
- When a report is about an older version, the pull request has moved since. Check which findings still apply. If it is about a
  state that was corrected so much that judging it is no use, `seneschal settle <number> --outdated --reason …` sets it aside,
  and the round does not count.

## 4. How findings are handled

- **A finding is unproven until it is shown on the code** or by a probe that was run: an input that gives a wrong
  result, a crash, or a text the code contradicts. Several reviewers saying the same proves nothing. In past rounds a
  quarter to a half of the findings held.
- **Every finding gets a verdict** in a CSV with the columns `finding,verdict,value,reason`.
  The verdict is `valid`, `partly`, `invalid` or `answered`; the value for the pull request is `before-merge`,
  `small-fix`, `decision` or `none`. Findings are numbered in the order of the report.
- **Rejected:** style changes the guidelines do not ask for, and guards for cases no caller produces.
- **Look for what the panel misses:** results that move without the text saying so, a text older than the last commit,
  and conflicts with what `main` merged meanwhile.
- **The owner decides** what changes behaviour or results. Each question states the situation, the measured effect,
  the options and a recommendation, so that it can be answered without the report. Small valid findings are fixed
  without asking.
- Fixes land as new commits on the branch (AGENTS.md, "Pull requests and merging"). The panel gets a second
  round only after large new changes: `settle` marks the version it saw, and Seneschal sets `review: panel` again when the
  branch's own commits since then change more than 100 lines of Python in `hisim/`, or more than 30 and golden references
  too. Small fixes, tests, texts, merges and a golden update alone need none. After two rounds Seneschal asks for no other, since
  each round's fixes would ask for the next; a person can still set the label. When findings of a round led to a change, another
  round begins only after that change is pushed. Until the panel is done the pull request is not called ready.

## 4a. Corrections in several pull requests, and new reference results

- **Corrections** in one or more pull requests of a stack are commits on top of each one's last commit. `seneschal carry begin
  1865=<commit> 1870=<commit> --reason …` merges them up through every pull request above, `seneschal carry` shows how far it
  is and which conflict needs a person, `seneschal carry solve <number> <commit>` hands in its solution, and `seneschal carry push` pushes all branches at once after the top was tested.
- **Reference results** (`golden_references/`) are calculated for a pull request with `seneschal references start <number>
  --reason …`. `seneschal references show <number>` compares old and new values. `accept` merges them into the pull request's
  branch, `reject` drops them. Only the expected houses may move, no KPI may appear or vanish unasked, and each large change
  needs an explanation in the description; otherwise ask the owner.

## 5. Which lenses are worth their time

The panel looks through about 20 lenses, for example `wiring` or `duplication`. `settle` ends a round and keeps the verdicts:

```bash
seneschal settle 1623 --verdicts verdicts.csv --acted 3 7   # findings 3 and 7 led to a change; nothing after --acted if none did
seneschal lenses                                            # per lens: findings, verdicts, useful ones, those only it found
```

`settle` refuses while a finding has no verdict, and the round holds the pull request back until then, so no round is
forgotten. The label is not taken off by hand to skip a first round. A lens is dropped on the numbers of this table, not on one bad round,
and only by the owner.
