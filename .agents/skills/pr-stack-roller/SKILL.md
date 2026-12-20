---
name: pr-stack-roller
description: >-
  End-to-end procedure for reviewing, fixing, golden-blessing, and rolling a stacked set of HiSim
  PRs through 2-slot CI using scripts/pr_stack_roller.py and the stacked run-ci workflow label.
  Activate whenever the user asks to review, fix, bless, or roll a stack of open PRs in HiSim.
---

# HiSim PR Stack Roller

Use this procedure to process a stack of open PRs (typically `bot/*` branches) from initial review
through 100% green CI while keeping the user's touchpoints to **(1) one consolidated decision
interview** and **(2) clicking Merge on GitHub**.

## Hard Guardrails

- **Never merge normal/feature PRs on GitHub** (the owner merges manually). Exception: after
  auditing a `golden-update.yml` bless PR, check out **only** the intended golden JSON files +
  `golden_references/manifest.json` into the corresponding feature PR.
- **Never rebase or force-push**; always propagate fixes with `git merge --no-edit`.
- **Never touch `/home/gemini/HiSim`**; work exclusively in dedicated worktrees (e.g.
  `/home/gemini/HiSim-wt1` and `/home/gemini/HiSim-wt2`).
- **Keep max 2 concurrent PRs** in CI / `golden-update.yml`.
- **Never silently widen `tests/time_resolution_tolerances.py` or skip/relax physics assertions**;
  always diagnose the root cause and ask the user via `ask_question`.
- **Always use the REST API** (`gh api -X PATCH repos/FZJ-IEK3-VSA/HiSim/pulls/<N>`) instead of
  `gh pr edit` for PR body/base updates.

---

## Phase 1: Discover Stack & Parallel Read-Only Review

1. Discover the ordered stack (bottom-up):
   ```bash
   python3 scripts/pr_stack_roller.py status --prs <N1> <N2> ...
   # or: python3 scripts/pr_stack_roller.py status --prefix bot/
   ```
2. Fan out parallel read-only subagents (`research` or `self` in read-only mode) covering 2–3 PRs
   each. Each reviewer checks:
   - Physics / controller correctness & edge cases
   - File-size ratchet (`scripts/check_file_size.py`, 750 code lines)
   - Static checks (`pylint --rcfile=.pylintrc`, `mypy`)
   - Whether goldens will move (normal `force_rewrite=false` vs key-retirement `force_rewrite=true`)
   - RenoVisor contract / KPI impact & open/follow-up beads in `.beads/issues.jsonl`
3. Present **one consolidated `ask_question` interview** with ample context and tradeoffs for every
   real design, scope, or governance decision (do not ask about trivial mechanical cleanups).

---

## Phase 2: Sequential Local Fixes & Verification

1. Apply all approved fixes bottom-up in the worker worktree, merging each fixed PR into the next
   PR in the stack (`git merge <prev> --no-edit`).
2. Before committing each PR, verify locally:
   - `pylint --rcfile=.pylintrc <changed_py_files>` (10/10)
   - `mypy <changed_py_files>` (0 issues)
   - `python scripts/check_file_size.py` (0 problems)
   - Targeted `pytest` for touched components/tests
3. Update each PR description with a concise summary of fixes, measured KPIs, and any follow-up
   beads opened.
4. Keep stacked PRs targeting their parent branch (`base=bot/<parent>`). **Do not** retarget to
   `main` early — the `run-ci` label triggers CI on `bot/**` while preserving single-PR diffs!

---

## Phase 3: Autonomous 2-Slot CI & Golden-Bless Loop

Launch `scripts/pr_stack_roller.py roll` as a single background task (0 LLM tokens while waiting):

```bash
python3 scripts/pr_stack_roller.py roll \
  --prs <N1> <N2> ... \
  --max-slots 2 \
  --bless <PR_MOVING_GOLDENS> \
  --bless-force <PR_RETIRING_KPI_KEYS>
```

React to its exit code:

### Exit `10` (`BLESS_READY`)
1. Fetch `origin/<bless_branch>` and run a golden diff audit against the PR branch:
   - Confirm **only** the expected setups moved and **0** unintended setups changed.
   - Confirm **0** unintended KPI key additions/removals and physical sanity (e.g. battery RT in
     78–90%, float noise excluded on untouched setups).
2. If unexpected drift or key changes appear → stop and ask the user.
3. If clean → check out **only** the intended `golden_references/*.json` files +
   `golden_references/manifest.json` from `origin/<bless_branch>`, commit, propagate up all
   downstream stack branches (`git merge --no-edit`), push, append the golden audit note to the PR
   body (noting the bless PR can be closed after merge), and re-launch `pr_stack_roller.py roll`
   (without `--bless` for that PR so it enters a normal CI slot).

### Exit `1` (`REAL_FAILURE`)
*(Known infra flakes — Azure cache DNS `EAI_AGAIN`, cold-LPG 600 s timeout, Podman container errors
— are already auto-retried once by the script before exiting.)*
1. Inspect `failures[*].log_tail` and reproduce locally in the worker worktree.
2. Classify the failure:
   - **Mechanical / clearly scoped** (e.g. `scripts/p3_parity_renamings.py` port index, lint/type
     issue, file-size ratchet, obvious test-floor update tied to an intentional parameter change):
     fix locally, verify `pylint` + `mypy` + `check_file_size.py` + failing `pytest`, commit,
     propagate cleanly up downstream branches, push (auto-retriggers CI on `run-ci`), and re-launch
     `pr_stack_roller.py roll`.
   - **Governance / physics / tolerance decision** (e.g. anything touching
     `tests/time_resolution_tolerances.py`, unexpected physics regression, or ambiguous behavior):
     diagnose the exact root cause locally and escalate to the user via `ask_question`.

### Exit `0` (`ALL_GREEN`)
Report the final merge checklist in bottom-up order and remind the user of any superseded bless PRs
to close after merge. Because stacked PRs target their parent branch (`bot/*`) and merge via normal
merge commits, merging bottom-up causes GitHub to auto-retarget each child PR to `main` with a
clean single-PR diff and valid green checks.
