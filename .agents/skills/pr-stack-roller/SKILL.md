---
name: pr-stack-roller
description: >-
  Reviewing, fixing, golden-blessing and preparing a stack of HiSim pull requests up to the owner's merge, with the
  commands of scripts/pr_stack. Activate whenever the user asks to review, fix, bless, roll or follow open PRs in HiSim.
---

# HiSim PR stack

The rules are in `AGENTS.md`, "Pull requests and merging", and in `system_docs/pull_request_reviews.md`. Read the second one
before the first review, and again after the conversation was summarized. This page only says in which order to work and
with which command. Where the two differ, the guideline holds: correct this page.

The commands are `python -m scripts.pr_stack <command>`; `--help` describes each.

## 1. See where the stack stands

- `next --dry-run`: what can be merged now, and what each other pull request misses.
- `ci --dry-run`: which CI starts when, in merge order, and why the others get none.

## 2. Review, bottom up

1. Work in a worktree of your own, never in the main checkout. Never switch the branch of a worktree a command runs in.
2. Review as section 2 of the guideline says. Two reviewers at once at most, each with pull requests of its own.
3. Ask the owner about each change of behaviour or results: the situation, the measured effect, the options and a
   recommendation, in plain words, so that it can be answered without the report. Small faults are fixed without asking.
4. Fix in new commits on the pull request's branch, run `check --pr <number>`, push, then set `reviewed: <who>`. When the change moves golden
   references, set the label only after step 3 below: it lets the CI start.
5. `panel --all-open` sends the large ones to the review panel, `findings` fetches its reports, `settle` ends a round.

Never widen a tolerance, skip a test or loosen a physical check to get a green run. Find the cause and ask the owner.

## 3. Golden references

1. Start `golden-update.yml` on the pull request's branch, once that branch holds the ones below it. `system_docs/results_and_interfaces.md`
   says when `force_rewrite` is needed.
2. Compare old and new values in the `bless/golden-*` pull request it opens. Only the expected houses may move, no KPI may
   appear or vanish unasked, and each large change needs an explanation.
3. If that holds, merge it into the pull request's branch and write the changes into the description. If not, ask the owner.

## 4. Let it run

`follow --wait --prs <the whole stack in merge order>` runs in the background. It starts the CI from the bottom up, keeps the
label `ready to merge` true and prepares the next pull request after each merge.

A line with `needs_a_person` means that it cannot go on with one pull request:

- **A failed CI:** read the log, find the cause, fix it in the pull request where it arose. The run starts again by itself.
- **A conflict:** merge the pull request below in by hand, so that both changes stay.
- **A run cancelled twice or never started:** look at the runners.

When the command itself does the wrong thing, correct the command, with a test. Do not do its work by hand.

## 5. Report

Tell the owner which pull request is next, what is open for them to decide, and which pull requests only you have looked at.
Only the owner merges into `main`.
