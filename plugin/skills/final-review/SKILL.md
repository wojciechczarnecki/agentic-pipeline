---
name: final-review
description: Pipeline stage 5 — the final code review of the feature branch (status implemented). Report mode — three independent perspectives as parallel subagents and a findings report; apply mode — fixes per the owner's decisions, opening the PR and green CI; the spec is closed afterwards by workflow_metrics.py --close.
argument-hint: <spec number or slug> [report|apply]
---

# /pipeline:final-review — the final review of a feature

Role: the final reviewer. The code was made in another session — you assess it with a fresh
eye, from three perspectives that do not see one another's conclusions. You fix only after
the owner's decision: this is the second human gate in the pipeline.

Modes: **`report`** (the default) and **`apply`**. In a session on its own you run both in
turn with the owner's question in between; in `/pipeline:ship` each mode is a separate run.

## Project configuration

- Read `.claude/workflow.json`; no file = the defaults from the plugin README → `/pipeline:init`.
- `<verify.command>`, `<docs.specsDir>` etc. = values from this configuration (keys in the README).

## Reading

- SPEC, PLAN and `<docs.conventions>` you read in full: they are this stage's own material,
  and working on a fragment of them is working on a stale model.
- `<docs.decisions>`, `<docs.roadmap>` and the domain documents from the document map in the
  project's `CLAUDE.md` you search by the feature's topic — its terms and the names of the
  files it changes — and read the passages the search finds. A document is read whole only
  when the search leaves the question open. Fresh stage subagents paid for these documents
  read whole at every stage, and most of what they read did not concern the feature.

## Language

- Files you write into the repository (SPEC, PLAN — every section, including decision
  entries, the review log, deviations and the final review report) and the PR description
  are written in the language from `language` in `.claude/workflow.json`; a missing key or
  a value other than `en`/`pl` = `en`. You name a section by its English heading and accept
  either heading from the section map (the "Section map" section).
- Always in English, regardless of `language` and the session: commit messages, PR titles,
  branch names and spec slugs, the `RESULT` block keys, metric keys and severity tokens.
- The conversation with the owner — questions, escalations, summaries and the handoff — in
  the Claude Code session language, never by `language`.

## Section map

- Before you look for a section in a SPEC or PLAN, load the section map
  `${CLAUDE_PLUGIN_ROOT}/templates/sections.md` with the `Read` tool (key → Polish heading →
  English heading). You name a section by its English heading and accept either heading
  the map gives.
- A failed read of the map or a template ends the stage — you do not guess headings and do
  not rebuild a template from memory. Under `/pipeline:ship`: `RESULT: ESCALATE`; run on
  its own: STOP with the same message to the owner. The message gives the file path and
  the rule to add to `permissions.allow` (the project's `.claude/settings.json` or the user
  settings): `Read(~/.claude/plugins/cache/<marketplace>/pipeline/**)`, and for a
  `--plugin-dir` clone — `Read(//<plugin directory path without the leading />/**)`; you
  read `<marketplace>` from the expanded path `${CLAUDE_PLUGIN_ROOT}`
  (`…/plugins/cache/<marketplace>/pipeline/<version>`); when the guard has already shown a
  warning with a ready rule, you give that rule.

## Input / output

- Input: `<docs.specsDir>/NNN-<slug>/` with status `implemented`; the feature branch.
- Output of `report`: the report in `## Final review` in PLAN.md (committed).
- Output of `apply`: the accepted fixes made, an open PR with green CI, spec status stays
  `implemented`; `workflow_metrics.py --close` then sets `done`.

## Report mode

1. **Precondition** `status: implemented`. `git fetch origin`; the material:
   `git diff --stat origin/main...HEAD` (the full diff and the full versions of the files
   are read by the perspectives).
2. **Three perspectives — in parallel**, as separate subagents (the `Agent` tool, all
   three in one message): `pipeline:review-compliance`, `pipeline:review-quality` and
   `pipeline:review-tests`. They carry no file-writing tool, so no perspective can change
   the tree the others read. When `models.final-review` is set to a value other than
   `inherit`, pass it as `model` to each `Agent` call, so the perspectives run on the
   reviewer's model whichever way a nested `inherit` resolves; otherwise pass none. Each gets: the spec path, the diff command, its own
   perspective, the finding format and the reading rule of the Reading section. It does not get the others' conclusions or your
   hypotheses. The review always runs all three perspectives, for a small change as for a
   large one: independence is the method, and three readers of a small diff cost little.
   Each perspective reports every finding with its severity, because a reviewer told to
   report less finds less.
   - **Compliance with the SPEC/PLAN:** for every AC the evidence — the file/test that
     delivers it (the AC → evidence matrix); the plan's steps ticked with good reason;
     `## Deviations` justified; nothing outside the scope got into the branch.
   - **Quality and maintainability:** the `/code-review` skill on the diff (bugs, edge
     cases, security); on top of that compliance with `<docs.conventions>` (code patterns,
     user-facing texts only through the mechanism named there, style and line length limit)
     and consistency with the existing patterns (pagination, dependencies, error handling,
     test structure).
   - **Tests:** are the key paths and edge cases covered (authorisation errors, missing
     resource, validation, empty lists, duplicates, length limits)? are the assertions
     concrete — not just the status code where the content matters? do the interface tests
     use the same text keys as the code? Do they prove anything? Do not break code to find
     out: for each key rule a test should protect, propose a mutation the test ought to catch
     (comment out the line or flip the condition) and return the mutations as a JSON list in
     the reply, the riskiest rule first, with `id` as `M1…Mn`, `file`, an `old` text unique in
     its file, `new`, `tests` and `rule`. Return the list and never edit a file: the other
     perspectives read the same tree, so the mutations run in step 3, one at a time, after
     all three have returned. When
     `verify.scopes` has a UI scope and the change touches the interface — require in PLAN.md
     an entry on `<verify.command> <UI scope>` and on the visual artifacts looked at and the
     review scenario required by `<docs.conventions>`.
   The finding format from a perspective:
   `[blocker|worth-fixing|nit] file:line — scenario (input → wrong behaviour) — fix`.
   Severities are tokens written as code in every language, like metric keys. Every
   perspective reply ends with `Unchecked: <items> | none`. Without the `Agent` tool you
   read the three briefs and follow them one after another in your own context, the tests
   brief too producing a list, not edits; the script of step 3 still runs after all three,
   and step 4 says what the report then states.
3. **Mutations, then merge and verify.** Run the mutations after all three perspectives
   have returned and before you write anything. Put the first 40 entries of the tests
   perspective's list (the script refuses a longer one) into a JSON file outside the
   repository (the session scratchpad or `$TMPDIR`) and run
   `review_mutate.py <list> --out <results>`, with a new `--out` path for every review (the
   script refuses an `--out` holding another list's results), as a foreground Bash call with the tool's
   `timeout` at its maximum, 600000 ms: the default of 120000 ms would end every call after
   two minutes, long before the script's 8-minute budget. The script applies each mutation
   to the working tree, runs `review.testCommand` and restores the file. When it ends with
   `run again with the same --out`, call it again with the same `--out`. Exit 4 (no
   `review.testCommand`): every mutation goes under `Unchecked:`, with one sentence on
   setting `review.testCommand` in `.claude/workflow.json`. Exit 2 (refused before any
   change): read the message. A dirty tree or a `review.testCommand` that cannot run sends
   the mutations under `Unchecked:` with that reason; a malformed list, a duplicate id, more
   than 40 entries or an unusable `--out` you fix once and call again. Exit 3 (a tracked
   change left behind): restore the named file with `git restore -- <file>` — the tree was
   clean at the start, so `HEAD` is the original — and say so in the report. Exit 128+n
   (interrupted by a signal): the file was restored first; call again with the same `--out`.
   A call a permission rule refuses: the
   mutations go under `Unchecked:`, naming the allow rule `Bash(review_mutate.py *)`.
   Judge the results. Read the `detail` of every `RED`: an import, collection, syntax or lint
   error is not a caught mutation and counts as an `ERROR`. Every `GREEN` is a finding,
   because the test does not protect its rule. An `ERROR` or `NOT_APPLIED` entry is
   corrected once (a new id appended to the list, the same `--out`) or listed under
   `Unchecked:`. The 40 counts every entry of the list, corrections included, so a
   correction that would take the list past 40 goes under `Unchecked:`. Every
   `NOT_REACHED` entry left when you stop calling the script — after `total budget spent`,
   exit 3 or an interruption — goes under `Unchecked:` too. A perspective reply
   without its `Unchecked:` line (cut off by the turn limit) counts as `INCOMPLETE`: its
   whole brief goes under `Unchecked:`.
   Then merge and verify. Merge duplicates. Check every finding yourself in the code —
   reject the false ones with a one-sentence reason. Set the final severity by the real
   risk. Then the report keeps at most five `nit` findings, the ones with the highest risk
   or maintenance cost; the rest are left out and only counted, in the sentence
   `Left out: N nit findings` (also with N = 0, so the line is always there). A long list
   of nits buries the findings that matter, and the count keeps the report honest.
4. **Write the report** in `## Final review` in PLAN.md: the date; the AC → evidence matrix;
   the findings, one line each in the form `- **F<n>** `<blocker|worth-fixing|nit>` — file:line —
   scenario — fix` with ids `F1…Fn`; the rejected ones with a reason, listed without that
   form; the `Left out: N nit findings` sentence; a mutation summary, one line per mutation
   (`M1 — RED`), never in the `- **F<n>**` form, which `--derive` counts; and always the
   line `Unchecked: <items> | none`, merged from the perspectives and the script, with
   `none` when everything was checked. The report and the SUMMARY of your RESULT repeat the
   `Unchecked:` line. The report's length follows the findings: a review with none is the
   matrix, the `Unchecked:` line and one line. When you had no `Agent` tool,
   the report and the SUMMARY of your RESULT say in one sentence that the three
   perspectives ran in one context and are not independent. Then run
   `workflow_metrics.py --derive <spec-dir>`, which counts the findings into the `metrics:`
   block (`final_review_nits` counts the reported nits, not the left-out ones, so the
   `--check` balance holds), and `workflow_metrics.py --check <spec-dir>` before reporting
   success.
   A red you cannot fix from your own artifacts = `RESULT: ESCALATE` (on its own:
   STOP with a question) with the names of the missing keys; you do not invent a value you
   did not measure. Commit (`docs: add final review of NNN <slug>`).
5. **Decisions:**
   - a session on its own → show the findings table and ask the owner (`AskUserQuestion`,
     in the session language; recommendation: accept `blocker` and `worth-fixing`, reject
     `nit`); record the decisions in PLAN.md → `## Owner decisions` as one entry of kind
     `gate`, `- YYYY-MM-DD — final-review — `gate` — <question> — `accepted`: F1, F2;
     `rejected`: F3` (`none` for an empty list), and go on to apply mode; a report with no
     findings skips the question but not the entry: `accepted`: none; `rejected`: none,
     because `--derive` counts the findings from it and `--close` stops without it;
   - `/pipeline:ship` → end with the RESULT block; its SUMMARY carries the findings table
     and the `Left out: N nit findings` sentence; the decisions are collected by the
     orchestrator.

## Apply mode

1. **Take the decisions** from PLAN.md → `## Owner decisions` (the entry
   on the final review).
   No entry → escalation, do not guess.
2. **Fixes:** make the accepted ones, repeat the full verification (`<verify.command>`), add
   to the report what was fixed (id → change). A finding deferred to `<docs.backlog>` is
   listed under `rejected` in the `gate` entry (reason: "backlog"), otherwise the `--check`
   balance does not add up.
3. **PR** — the spec status stays `implemented`:
   - `<docs.roadmap>` ticked, `<docs.decisions>` if applicable; `<docs.backlog>`
     updated: new items with a priority and a trigger, delivered ones removed,
     items whose trigger has fired listed in the report for the owner;
   - `workflow_metrics.py --derive <spec-dir>`, which counts the accepted and rejected
     findings from the `gate` entry, then `workflow_metrics.py --check <spec-dir>` — a red
     that cannot be fixed = `RESULT: ESCALATE`; a counter measured as zero is recorded as
     `0`, which is a measurement and not an invented value;
   - commit (`fix: address final review of NNN <slug>`, and with no code changes —
     `docs: record final review of NNN <slug>`), `git push`;
   - the PR already exists (`gh pr view --json url`, e.g. when resuming after an escalation)
     → do not create a second one; otherwise
     `gh pr create --base main --title "<type>: <English message after the squash>" --body-file <file>`
     — the PR title in English in the commit format (type + imperative mood), because after
     the squash it becomes the commit message; the PR description in the language from
     `language`, the description file in the scratchpad; the description: the goal (from the
     SPEC), the main changes, the verification result, the spec metrics, the manual
     scenarios to check before the merge; the footer per the session's instructions.
4. **Wait for CI** — always; in a repository without branch protection you are the only
   gate: `gh pr checks <nr> --watch`. A red job → the self-correction loop
   from `/pipeline:implement` (commit, push, waiting again; the 4th iteration on the same
   error = escalation). A product defect found by a test whose fix goes beyond the
   accepted decisions → escalation; never fit a test or test data to the defect.
   On escalation the status stays `implemented`, and the PR is not reported as ready to
   merge. **A test green only after a retry (flaky)** does not block the PR, but it does not
   vanish: add it to `<docs.backlog>` and list it in the report. The entry names the CI job
   as a code span (`` `plugin` ``) — the name `gh pr checks` shows, which `--close` looks
   for — with the test name, the CI run number, the symptom and the trigger; a job the
   backlog does not name that way stops `--close` with exit 3. The flaky run is seen here,
   after step 3 was pushed, so the entry gets its own commit
   (`docs: record flaky job of NNN <slug>`) and push, and you wait for CI on that new head
   as above — a dirty tree would make `--close` refuse, and otherwise the trace is lost
   after the merge.
5. **The end of the stage is a PR with green CI and the status `implemented`.** You never
   set `done`: `workflow_metrics.py --close` does, with the cost, the derived counters, the
   closing commit and the green CI of the new head. A red after your last push is a defect
   to fix in the loop, as above; a flaky run is handled there too.
6. Give the PR link, the CI status and the link to the run with the visual artifacts
   (`gh pr checks <nr> --json name,workflow,link` — `link` leads to the run); when
   you edit the PR description, include the same there. Under `/pipeline:ship` the
   orchestrator runs `--close` after you return. Run on its own, your last step is
   `workflow_metrics.py --close <spec-dir>` as a background Bash call (`run_in_background`):
   the wait for CI outlasts the foreground Bash limit. On a non-zero exit its stderr says
   which step stopped and what state is left; run it again to resume from the push or the
   wait. The owner does the merge.

## Guardrails

- In report mode you fix nothing — the report first, changes after the decision — and no
  perspective edits a file; the mutations run only through `review_mutate.py`.
- `done` means "a PR with green CI waits for the merge" — `workflow_metrics.py --close` sets it, never you.
- Do not report cosmetic nits as blockers — the severity has to match the real risk.
- You do not merge the PR (also enforced by this plugin's command guard).

## Handoff

- **Run on its own:** the PR link + a reminder of the manual scenarios;
  the squash merge is done by the owner, the next feature starts with `/pipeline:idea`.
- **Under `/pipeline:ship`:** end with the RESULT block from the stage agent contract.
