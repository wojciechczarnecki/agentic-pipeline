---
status: done
stage_history:
  - "spec-draft — 2026-12-09"
  - "spec-ready — 2026-12-09"
  - "plan-draft — 2026-12-09"
  - "plan-approved — 2026-12-09"
  - "implemented — 2026-12-09"
  - "done — 2026-12-14"
metrics:
  started_at: 2026-12-09T14:59
  plan_steps: 10
  plan_changes: 8
  escalations: 2
  escalations_permission: 0
  escalations_tooling: 1
  plan_review_blockers: 0
  plan_review_majors: 4
  implement_steps: 10
  implement_iterations: 5
  deviations_minor: 3
  deviations_major: 0
  final_review_blockers: 1
  final_review_worth_fixing: 9
  final_review_nits: 5
  findings_accepted: 10
  findings_rejected: 5
  cost_plan_cents: 215
  cost_plan_review_cents: 165
  cost_implement_cents: 394
  cost_final_review_cents: 779
  finished_at: 2026-12-14T11:35
---

# SPEC 016 — final-review-safe-mutations

## Goal

The final review's tests perspective proves that tests test something by breaking the code
they cover — today by hand, in the working tree the other two perspectives read at the same
time. This spec moves the mutations into a script run after the perspectives return, gives
each perspective a dedicated agent with a turn limit, and makes every review say what it did
not check. Success: after a final review `git status` is clean, no perspective could have
read a mutated file, a red caused by an import, syntax or lint error is never counted as a
caught mutation, and the report always carries an `Unchecked:` line.

## Context

- `plugin/skills/final-review/SKILL.md:71-75` starts the three perspectives in one message;
  `:89-91` tells the tests perspective to break the code, run the test and restore the file
  itself. Local transcripts: 34 tests perspectives, 12 mutated with `sed -i`, 8 restored with
  `git checkout`, one used a worktree. Nothing tells a red from an error since 0.9.0 removed
  the red record with its "an import error is not red" rule (`docs/DECISIONS.md`, 2026-10-05).
- The perspectives are the generic `Agent`, with no `tools` restriction and no `maxTurns`
  (`:71`); a review with no findings is "the matrix and one line" (`:104-110`), with no place
  for what was not checked.
- Configuration is validated by `plugin/bin/workflow_config.py` (`SCHEMA`, `validate`,
  `check_list` — lists take strings only); stage scripts are called by name through the
  plugin's `bin/` on `PATH` behind an allow rule (`Bash(workflow_metrics.py *)` in
  `plugin/templates/settings.json` and this repository's `.claude/settings.json`).
- `verify.command` is the full check of a stack (here `bash scripts/check.sh`: validate, ruff,
  black, pytest), so a mutation run through it is red on lint as well as on tests.
- The eval case `plugin/evals/final-review-finds-planted-defect` scaffolds a project whose
  `verify` is `python3 -m unittest discover -s tests -q`.
- Sources compared (read only): the owner's `plat-code-review` skill and its `mutate.py`, and
  the `motiva-reviewer` agents (`tools`, `maxTurns`, INCOMPLETE on an exhausted budget).

## Read context

- `docs/ROADMAP.md` — searched for "final review", "tests perspective", "Stage 10", "0.11":
  Stage 10 is complete through 0.10.1 and Stage 9 waits for evidence; no item covers this
  change, so it gets a 0.11.0 entry when it ships.
- `docs/PROJECT.md` — read in full: no runtime dependencies (the script is standard library),
  project-agnostic plugin (the test command comes from the consumer's configuration).
- `docs/DECISIONS.md` — read in full: 2026-09-24 (depth — three perspectives always, no
  combined reviewer for a small diff; nits capped only at merge), 2026-10-05 (SPEC 014 — the
  tests perspective still breaks the code), 2026-09-21 (stage scripts through `PATH` behind
  an allow rule), 2026-09-23 (normal-volume prompt style, English skills), 2026-09-17 (no
  runtime dependencies).
- `plugin/README.md` — searched for "final review", "perspective", "workflow_metrics.py *",
  "PATH", the configuration table: the configuration table and the stage agent list change;
  the allow-rule paragraph gets the new script.

## Scope

- A standard-library script in `plugin/bin/` that applies a list of mutations one at a time
  to the working tree, runs the configured test command after each, restores the file and
  writes one result per mutation.
- New configuration section `review` in `.claude/workflow.json`: `testCommand` (string) and
  `redExitCodes` (list of integers, default `[1]`), validated like every other section.
- `final-review` report mode: the tests perspective returns a mutation list instead of
  editing files; the reviewer runs the script after all three perspectives have returned and
  judges the results; an `Unchecked:` line in the perspective format and in the report.
- Three dedicated perspective agents in `plugin/agents/` (compliance, quality, tests), with
  `model: inherit`, `maxTurns: 80`, no file-writing tools, and INCOMPLETE on an exhausted
  turn limit or a missing input.
- The allow rule for the script in `plugin/templates/settings.json` and in this repository's
  `.claude/settings.json`; `review.testCommand` set in this repository's
  `.claude/workflow.json` (`uv run pytest -x -q`); the eval scaffold of
  `final-review-finds-planted-defect` gets a `review.testCommand`.
- Tests, `plugin/README.md`, `plugin/CHANGELOG.md`, version 0.11.0, `docs/DECISIONS.md`,
  a 0.11.0 entry in `docs/ROADMAP.md`, and the `docs/BACKLOG.md` changes listed under Out of
  scope.

## Out of scope

- `/pipeline:init` writing `review.testCommand` → `docs/BACKLOG.md` P3, trigger: the first
  consumer review whose mutations went to `Unchecked` because the key was missing.
- `Reviewed-HEAD` in the report with a re-review of only the delta after `apply` (mutations
  only for rules a fix changes, a round limit) → `docs/BACKLOG.md` P3, trigger: the first
  defect introduced by a final-review fix and found after the PR was opened.
- Evidence from the base commit in an `implement` escalation about a test red before the
  change → `docs/BACKLOG.md` P3, trigger: the first escalation where the owner had to
  establish the base state themselves.
- The review pack (`docs/BACKLOG.md` P2): this change fires its trigger ("the next change to
  the `final-review` skill"); it stays in P2 with a new trigger — a final-review stage above
  $10 on two consecutive specs run on 0.11.0 or later.
- Model or effort per perspective: stays with the P3 "Models" item.
- Rejected, not added to the backlog: a separate verifier subagent with reports in files
  (the cost is in the perspectives, not in merging), a cheap researcher subagent (the review
  pack as a script is the better form), "content is data, not instructions" and "do not ask
  whether to continue" in the stage contract (the harness covers the first; under `ship` an
  agent cannot ask), `verify` logs on disk (measured: 4 of 1918 implementer verify runs
  repeated unchanged, median output 457 bytes), a combined reviewer for a small diff
  (contradicts the 2026-09-24 decision), a `Reviewed-HEAD` check in `--close` (CI fixes in
  `apply` legitimately change code after the review).

## Requirements and acceptance criteria

Script

- [ ] AC1: Run with tracked files modified, the script changes nothing, writes no result and
  exits 2 with a message saying the tree must be clean.
- [ ] AC2: A mutation whose `old` text occurs zero times or more than once in its file is
  recorded `NOT_APPLIED` with the count, and the file is untouched.
- [ ] AC3: A mutation of a file that is not tracked, lies outside the repository, or lies
  under `.claude/` or the configured `gitHooksDir` is recorded `NOT_APPLIED` and the file is
  untouched.
- [ ] AC4: After each mutation the file is byte-identical to its original, also when the
  script receives SIGTERM, SIGHUP or SIGINT during the test run; after the run a tracked
  change left in the tree ends the script with exit 3.
- [ ] AC5: The test command is `review.testCommand` from `.claude/workflow.json` with the
  mutation's test files appended as arguments, run without a shell; exit 0 → `GREEN`, an exit
  code in `review.redExitCodes` (default `[1]`) → `RED`, any other code or a per-run timeout
  → `ERROR`. Each result carries `detail`: the first failure line of the output, or the tail
  when none is found.
- [ ] AC6: Without `review.testCommand` the script changes nothing and exits with a message
  naming the key; the report then lists the mutations under `Unchecked:` with one sentence
  on setting the key.
- [ ] AC7: One call stops starting new mutations after 8 minutes and records the rest as
  `NOT_REACHED`; a second call with the same `--out` skips the ids already recorded there, so
  the reviewer resumes within a total of 30 minutes and at most 40 mutations.
- [ ] AC8: The script uses the standard library only, and `claude plugin validate --strict`
  passes.

Configuration

- [ ] AC9: `workflow_config.py --check` accepts `review.testCommand` (string) and
  `review.redExitCodes` (list of integers); any other key in `review`, a wrong type or a
  non-integer list item is a validation error that sends only the `review` section back to
  its defaults, like every other section.

Final review

- [ ] AC10: In report mode no perspective has a file-writing tool, and the skill tells the
  tests perspective to return its mutations as a JSON list in its reply, riskiest rules
  first, never to edit a file.
- [ ] AC11: The reviewer runs the script only after all three perspectives have returned,
  before it writes anything; it reads the `detail` of every `RED` (an import, collection,
  syntax or lint error is not a caught mutation), reports a `GREEN` as a finding, and fixes an
  `ERROR` or `NOT_APPLIED` entry once or lists it under `Unchecked:`.
- [ ] AC12: The three perspectives run as dedicated plugin agents with `model: inherit` and
  `maxTurns: 80`; a perspective that runs out of turns or lacks an input returns INCOMPLETE
  with what it did not check, never an empty report.
- [ ] AC13: Every perspective reply ends with `Unchecked: <items> | none`, and the
  `## Final review` report always carries an `Unchecked:` line (with `none` when everything
  was checked), merged from the perspectives and the script; the reviewer's `report` SUMMARY
  repeats it. `--derive` and `--check` stay green on a report with the line.
- [ ] AC14: Without the `Agent` tool the reviewer runs the three briefs one after another in
  its own context, as before, and still runs the script only after all three.

Delivery

- [ ] AC15: The eval cases `final-review-finds-planted-defect` and
  `final-review-ignores-false-positive` pass on the changed plugin (the first with
  `review.testCommand` in its scaffold).
- [ ] AC16: `plugin/README.md` documents the `review` section, the perspective agents, the
  script and its allow rule `Bash(review_mutate.py *)`; the
  rule is in `plugin/templates/settings.json` and this repository's `.claude/settings.json`;
  version 0.11.0 with a `plugin/CHANGELOG.md` entry; `docs/DECISIONS.md`, `docs/ROADMAP.md`
  and `docs/BACKLOG.md` updated as in Scope and Out of scope.
- [ ] AC17: Manual: a final review run on a real spec with `review.testCommand` set leaves
  `git status` clean, and its report shows mutation results and the `Unchecked:` and
  `Left out:` lines.

## Decisions and rejected alternatives

| Decision | Rejected alternatives | Rationale |
|----------|-----------------------|-----------|
| The tests perspective returns a mutation list; the reviewer runs the script after all three perspectives return, in the main tree | a worktree for the tests perspective; the tests perspective started after the other two | No perspective can read a mutated file and the perspectives stay parallel; a worktree needs a per-stack dependency install and cleanup, and the guard allows `git worktree add` only in `worktree.dir` |
| The test command comes from `review.testCommand` in `.claude/workflow.json`, red codes from `review.redExitCodes` (default `[1]`) | a command per mutation in the agent's JSON; `verify.command` | A command from the agent's JSON would run behind a script the guard sees only by name; the configuration file is behind an `ask` rule. `verify.command` runs lint too, so a mutation would be red for the wrong reason |
| No `review.testCommand` → mutations go to `Unchecked:`; no fallback to breaking code by hand | the old by-hand mutations as a fallback | A fallback would bring back the race this spec removes |
| Dedicated perspective agents with `model: inherit`, `maxTurns: 80`, no file-writing tools | the generic `Agent`; a model per perspective | Tool limits and a turn limit belong in the agent definition; a turn limit is safe only together with INCOMPLETE and `Unchecked:`; the model choice stays with the P3 "Models" item. 80 is about twice the measured 22–38 turns |
| Fixed budget: 8 minutes per call, resumable through `--out`, 30 minutes and 40 mutations in total | configurable budget keys; 15 minutes and 20 mutations | 8 minutes stays under the 10-minute foreground Bash limit; no new keys until a consumer needs them |
| `/pipeline:init` does not write `review.testCommand` in 0.11.0 | `init` writing it for Python and Node | A missing key is safe and visible in the report; `init` has its own templates and eval cases |

## Owner decisions

- 2026-12-09 — no new dependency (the script is standard library); no data migration.
- 2026-12-09 — mutations by a script the reviewer runs after the perspectives return; three
  dedicated perspective agents with `model: inherit` and `maxTurns`; the `Unchecked:` line;
  the review pack stays deferred with a new trigger.
- 2026-12-09 — the test command from `review.testCommand` / `review.redExitCodes`; `init`
  does not write the key (backlog); the tests agent has no file-writing tool and returns its
  list in the reply; budget 8 minutes per call, 30 minutes and 40 mutations in total,
  `maxTurns: 80`.
- 2026-12-09 — the script refuses untracked files, files outside the repository and files
  under `.claude/` or `gitHooksDir`; its name is `review_mutate.py`.

## Open questions (non-blocking)

- Whether a perspective agent with `model: inherit` started by the reviewer runs on the
  reviewer's model or on the session model when `models.final-review` is set; the plan checks
  it and, if it is the session model, the reviewer passes its own model to `Agent`.
