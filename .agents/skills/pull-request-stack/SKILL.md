---
name: pull-request-stack
description: >-
  Reviewing, fixing, golden-blessing and preparing a stack of HiSim pull requests up to the owner's merge, with the
  program Seneschal. Activate whenever the user asks to review, fix, bless, restack or follow open PRs in HiSim.
---

# HiSim PR stack

The rules are in `AGENTS.md`, "Pull requests and merging", and in `system_docs/pull_request_reviews.md`. Read the second one
before the first review, and again after the conversation was summarized. This page only says in which order to work and
with which command. Where the two differ, the guideline holds: correct this page.

The commands are `seneschal <command>`; `--help` describes each. They ask the running program, which does the work.

## 1. See where the stack stands

- `next`: what can be merged now.
- `status`: every stack in merge order, what each pull request misses and what happens next.
- `problems`: what needs a person.

## 2. Review, bottom up

1. Work in a worktree of your own, never in the main checkout.
2. `hold <number> --reason …` before you change a pull request, `release <number>` afterwards.
3. Review as section 2 of the guideline says. Two reviewers at once at most, each with pull requests of its own.
4. Ask the owner about each change of behaviour or results: the situation, the measured effect, the options and a
   recommendation, in plain words, so that it can be answered without the report. Small faults are fixed without asking.
5. Fix in new commits on top of the pull request's last commit and run `python -m scripts.check_branch --pr <number>`; the
   worktree needs no branch for that. Set
   `reviewed: <who>` when the obvious faults are fixed.
6. Hand the commits of all pull requests you corrected to `carry begin`. It takes them up through the stack; you solve the
   conflicts it names (`carry solve`), test the top and say `carry push`. Do not merge or push branches of the stack by hand.
7. Large ones go to the review panel by themselves. `findings` shows the reports, `settle` ends a round.

Never widen a tolerance, skip a test or loosen a physical check to get a green run. Find the cause and ask the owner.

## 3. Golden references

1. `references start <number> --reason …`, once the pull request holds the ones below it and its report is judged.
   `system_docs/results_and_interfaces.md` says when `--rewrite` is needed; the workflow calls it `force_rewrite`.
2. `references show <number>` compares old and new values. Only the expected houses may move, no KPI may appear or vanish
   unasked, and each large change needs an explanation.
3. If that holds, `references accept <number> --reason …` and write the changes into the description. If not, ask the owner.

## 4. When something needs a person

- **A failed CI:** `failures <number>` separates the tests that really fail from comparisons with old references. Find the
  cause and correct it in the pull request where it arose. The run starts again by itself.
- **A conflict:** solve it so that both changes stay.
- **A run cancelled twice or never started:** look at the runners.

When the program itself does the wrong thing, correct the program, with a test. Do not do its work by hand.

## 5. Report

Tell the owner which pull request is next, what is open for them to decide, and which pull requests only you have looked at.
Only the owner merges into `main`.
