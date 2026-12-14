# PLAN 016 — final-review-safe-mutations

## Owner summary

- **Approach:** A new standard-library script `plugin/bin/review_mutate.py` applies the
  tests perspective's mutations one at a time in the main tree, runs `review.testCommand`
  (new, validated `review` section) without a shell, restores each file byte for byte (also
  on SIGTERM/SIGHUP/SIGINT) and writes one result per mutation to a resumable file outside
  the repository. The three perspectives become plugin agents `review-compliance`,
  `review-quality`, `review-tests` (`model: inherit`, `maxTurns: 80`, no Write/Edit); the
  tests perspective returns a JSON list instead of editing; the reviewer runs the script
  after all three return and every report carries an `Unchecked:` line.
- **Main risks:** `.claude/settings.json` and `.claude/workflow.json` sit behind `ask` rules,
  so step 6 may need the owner's approval of the edit (escalated as `permission` if refused);
  the perspectives keep `Bash` (they need `git diff`), so "no file-writing tool" means no
  Write/Edit/NotebookEdit and a written rule, not a sandbox; the live eval runs of step 10
  cost real money and need the sandbox backend.
- **New dependency:** no — the script is standard library (SPEC → Owner decisions,
  2026-12-09).
- **Data migration:** no (SPEC → Owner decisions, 2026-12-09).
- **Manual scenarios for the owner:** 1 — a final review of a real spec with
  `review.testCommand` set leaves `git status` clean and its report shows mutation results,
  `Unchecked:` and `Left out:` (AC17).

## Approach

Read for this plan:

- `specs/016-final-review-safe-mutations/SPEC.md` — read in full.
- `docs/CONVENTIONS.md` — read in full (tests as subprocesses on plain `python3`, standard
  library in `plugin/bin`, eval cost policy, `eval.sh` refuses a dirty `plugin/`, scripts
  called through `PATH` behind an allow rule).
- `docs/DECISIONS.md` — searched for "perspective", "final review", "workflow_metrics.py *",
  "PATH": the 2026-09-24 rows (three perspectives always; nit cap only in the merge, never in
  the perspectives' prompts; perspectives counted as descendants of the stage agent in
  `--record-cost`), 2026-09-21 (scripts by name through `PATH`), 2026-10-05 (tests
  perspective still breaks code — superseded by this spec's new row).
- `docs/ROADMAP.md` — searched for "0.10", "Stage 10", "final review": the last release is
  the 0.10.1 item under Stage 10; Stage 9 follows it in the file.
- `docs/BACKLOG.md` — searched for "final review", "perspective", "review pack", "Models":
  the P2 "Review" item (review pack) and the P3 "Models" and "Stages" items.
- `plugin/README.md` — searched for "perspective", "Stage agents", "workflow_metrics.py *",
  the configuration table, "Implementation and review", "Recording cost".
- Code read in full: `plugin/skills/final-review/SKILL.md`, `plugin/agents/reviewer.md`,
  `plugin/bin/workflow_config.py`, `plugin/templates/settings.json`, `.claude/settings.json`,
  `.claude/workflow.json`, `plugin/evals/final-review-finds-planted-defect/` (case, scaffold,
  criteria); the tests that pin these files: `test_review_depth.py`,
  `test_plugin_structure.py`, `test_stage_contract.py`, `test_language_contract.py`,
  `test_workflow_config.py` (list of tests), `test_release_0_10_1.py`; searched
  `workflow_metrics.py` (`STAGE_AGENTS`, `stage_of`, `owning_stage`), `spec_forms.py`
  (`FINAL_FINDING`), `test_eval_cases.py`, `test_init_templates.py`, `tests/test_documents.py`,
  `scripts/eval_receipt.py` (`PREFIX_RULES`), `scripts/eval.sh` (options).

### Design

**Configuration.** `SCHEMA["review"] = {"testCommand": str, "redExitCodes": list}`;
`defaults()` gains `"review": {"redExitCodes": [1]}` (no default `testCommand`: absent means
"not configured"). `check_list` checks `review.redExitCodes` items as `int` and not `bool`;
every other list keeps the string rule. `load_sections` already drops a faulty top-level
section alone, so a bad `review` falls back to `{"redExitCodes": [1]}` and `--check`
(through `load`) exits 1 with the message — no new mechanism.

**Script `plugin/bin/review_mutate.py`** (executable, `#!/usr/bin/env python3`, imports
`workflow_config` from its own directory like `workflow_metrics.py` does):

```
review_mutate.py <mutations.json> --out <results.json>
mutation: {"id": str, "file": str, "old": str, "new": str,
           "tests": [str, ...] (optional), "rule": str (optional)}
result:   {"id", "file", "rule", "status", "detail", "exit_code": int | null, "seconds": float}
out file: {"elapsed_seconds": float, "results": [result, ...]}
status:   GREEN | RED | ERROR | NOT_APPLIED | NOT_REACHED
exit:     0 call finished · 2 refused before any change · 3 tracked change left after the
          run · 4 `review.testCommand` not set · 128+n interrupted by signal n (file restored)
```

- Order of checks, all before any change: usage and input shape (a JSON list of objects,
  unique non-empty `id`, non-empty `old`, at most 40 entries → else exit 2 naming the rule);
  `--out` resolved outside the repository's work tree (else exit 2 — an untracked file there
  would leave `git status` dirty); `review.testCommand` from `load_sections` (missing → exit 4,
  the message names `review.testCommand` and `.claude/workflow.json`, and prints any config
  problem); clean tree `git status --porcelain --untracked-files=no` (else exit 2, "the tree
  must be clean").
- Per mutation, `NOT_APPLIED` with a reason and no write when: `file` resolves (symlinks
  followed) outside the repository root, is not tracked (`git ls-files --error-unmatch`), or
  its resolved repository-relative path lies under `.claude/` or the configured
  `gitHooksDir`; the UTF-8 bytes of `old` occur zero or more than once (detail names the
  count); a `tests` entry starts with `-` or its path part (before `::`) is not a tracked
  file.
- Run: `shlex.split(testCommand) + tests`, `subprocess.Popen(..., start_new_session=True)`,
  stdout and stderr merged, cwd = repository root, no shell. Exit 0 → `GREEN`; in
  `review.redExitCodes` → `RED`; anything else → `ERROR`. `detail` = the first line matching
  a failure pattern (`FAILED `, `ERROR `, `FAIL:`, `ERROR:`, `E   `, `Traceback`, `…Error:`,
  `…Exception:`), followed by ` | ` and the first `…Error:` / `…Exception:` line when that is
  a different line (unittest's `ERROR: test_x (unittest.loader._FailedTest…)` header alone
  does not show that it is an `ImportError`, which AC11 needs the reviewer to see), else the
  last three non-empty lines, cut to 300 characters.
- Restore in a `finally`: write the original bytes back, read them again and compare; a
  mismatch or, after the whole call, a non-empty `git status --porcelain
  --untracked-files=no` → exit 3 with the paths.
- Signals: handlers for SIGTERM, SIGHUP, SIGINT raise an internal exception; the running
  test process group gets `killpg(SIGTERM)`, then `SIGKILL` after 5 s; the `finally`
  restores the file; the current mutation is recorded `NOT_REACHED` ("interrupted"); the out
  file is written; exit 128+n.
- Budget (module constants, monkeypatched in tests): `CALL_SECONDS = 480` — no mutation
  starts after it, the rest are `NOT_REACHED`; `RUN_SECONDS = 300` per run; `HARD_SECONDS =
  540` — a run's timeout is `min(RUN_SECONDS, HARD_SECONDS − call elapsed, TOTAL_SECONDS −
  total elapsed)`, so a call ends under the 10-minute Bash limit; a run killed by its own
  `RUN_SECONDS` is `ERROR` ("timed out after 300 s"), one killed because the budget was
  shorter is `NOT_REACHED`; `TOTAL_SECONDS = 1800` summed in the out file's
  `elapsed_seconds` across calls — once spent, nothing starts and the rest are `NOT_REACHED`
  ("total budget spent"). A second call with the same `--out` loads it and skips every id
  whose status is not `NOT_REACHED`. The out file is written atomically (temp file +
  `os.replace`) after every mutation.
- Stdout ends with one summary line: counts per status and either `run again with the same
  --out`, `total budget spent` or `done`.

**Perspective agents** `plugin/agents/review-compliance.md`, `review-quality.md`,
`review-tests.md`: frontmatter `name`, `description`, `model: inherit`, `maxTurns: 80`,
`tools:` — compliance and tests `Read, Grep, Glob, Bash`, quality `Read, Grep, Glob, Bash,
Skill` (it runs `/code-review`); none has `Write`, `Edit`, `NotebookEdit` or `Agent`, and none
loads a skill or carries the stage contract (they are not stage agents). Body: the frame
only — you are one of three independent perspectives of the final review, the brief comes in
the prompt; never change a file (no `sed -i`, no redirection into a tracked file, no `git
checkout`/`restore`/`stash`), because the other perspectives read the same tree; the finding
format; keep about ten turns in reserve and, when the turns run short or an input (the spec,
the diff) is missing, reply `INCOMPLETE` with what was checked and what was not, never an
empty reply; the reply's last line is `Unchecked: <items> | none`. `review-tests.md` adds the
mutation JSON shape, with ids `M1…Mn` (never `F<n>`, the finding ids). Like report step 2,
the agent files are perspective prompts and carry no cap or severity filter on findings
(`docs/DECISIONS.md`, 2026-09-24). The briefs themselves stay in the skill's step 2, because without the
`Agent` tool the reviewer follows them in its own context (AC14). The names do not collide
with `STAGE_AGENTS` in `workflow_metrics.py`, and `--record-cost` already counts them through
`parentAgentId` as descendants of the reviewer.

**Model (open question of the SPEC).** Whether `inherit` in a nested agent means the parent's
or the session's model is not settled by anything in this repository. The skill makes it
moot: when `models.final-review` is set to a value other than `inherit`, the reviewer passes
that value as `model` to each `Agent` call; otherwise it passes none. Both readings of
`inherit` then give the reviewer's model.

**Skill `final-review`, report mode** — numbering kept (tests pin steps 2–5):
- Step 2: perspectives started as `pipeline:review-compliance`, `pipeline:review-quality`,
  `pipeline:review-tests`, all three in one message, with the model rule above. The tests
  brief replaces "break the code … restore the file" with: for each key rule a test should
  protect, propose a mutation that the test ought to catch, returned as a JSON list in the
  reply (shape above), riskiest rule first, `old` unique in its file; never edit a file. Every
  perspective reply ends with `Unchecked:`. Without the `Agent` tool the reviewer reads the
  three briefs and follows them one after another, the tests brief too producing a list, not
  edits. The text of step 2 must keep passing `PERSPECTIVE_FILTERS` in
  `test_review_depth.py`: no "at most", "up to", "maximum", "limit to", "only … findings" or
  a number before a severity token in it; the 40-entry cap is stated in step 3.
- Step 3 opens with **Mutations**, after all three perspectives have returned and before you
  write anything: the first 40 entries of the list into a JSON file outside the repository
  (the session scratchpad or `$TMPDIR`); `review_mutate.py <list> --out <results>` as a
  foreground Bash call with the tool's `timeout` at its maximum, 600000 ms (the default of
  120000 ms would kill every call after two minutes, long before the 8-minute call budget);
  on `run again with the same --out` call again with the same `--out`; exit 4 → every mutation
  under `Unchecked:` with one sentence on setting `review.testCommand` in
  `.claude/workflow.json`; exit 2 (dirty tree) → the mutations under `Unchecked:` with the
  reason; exit 3 → restore the named file with `git restore -- <file>` (the tree was clean
  at the start, so `HEAD` is the original) and note it in the report; a call refused by a
  permission rule → under `Unchecked:` naming the allow rule `Bash(review_mutate.py *)`.
  Judging: read the `detail` of every `RED` — an import, collection, syntax or lint error is
  not a caught mutation and counts as `ERROR`; every `GREEN` is a finding (the test does not
  protect its rule); an `ERROR` or `NOT_APPLIED` entry is corrected once (a new id appended
  to the list, the same `--out`) or listed under `Unchecked:`; the 40 cap counts every entry
  of the list, corrections included, so a correction that would take the list past 40 goes
  to `Unchecked:` instead (the script refuses a 41-entry list with exit 2); `NOT_REACHED` after `total
  budget spent` goes to `Unchecked:`. A perspective reply without its `Unchecked:` line (cut
  off by the turn limit) counts as `INCOMPLETE`: its whole brief goes to `Unchecked:`. Then
  the existing merge-and-verify text.
- Step 4: the report carries a mutation summary (id → status, one line each, never in the
  `- **F<n>**` finding form, which `--derive` counts) and always the
  line `Unchecked: <items> | none`, merged from the perspectives and the script; the RESULT
  SUMMARY repeats it. A review with no findings is "the matrix, the `Unchecked:` line and one
  line".
- `plugin/agents/reviewer.md` METRICS `report`: SUMMARY also repeats the `Unchecked:` line.
  `plugin/skills/ship/SKILL.md` → Gate: final review step 2 shows the `Unchecked:` line with
  the findings table.

Variants considered: (a) briefs in the agent files and the skill only naming them — one
copy, but the no-`Agent` path would have to `Read` plugin files at run time, and
`test_review_depth.py` pins the brief text in the skill; (b) briefs in the skill, agent
files carrying the frame — chosen: the no-`Agent` path stays "as before" and the tests that
pin step 2 keep their subject. For the 40 cap: (a) the script records the surplus as
`NOT_REACHED` — a resume loop that never ends; (b) the script refuses a longer list and the
reviewer trims, riskiest first — chosen, the surplus goes to `Unchecked:`.

Patterns reused: `sys.path.insert(0, bin)` and subprocess tests on `python3` as in
`plugin/tests/test_workflow_config.py` and `test_close.py`; temporary git repositories built
in `tmp_path` as in `test_close.py`; the per-release changelog test of
`test_release_0_10_1.py`; `scaffold()` and `run()` helpers of `test_eval_cases.py`.

## AC → steps matrix

| AC | Steps | Proving test |
|----|-------|--------------|
| AC1 | 2 | `plugin/tests/test_review_mutate.py::test_a_dirty_tree_is_refused` |
| AC2 | 2 | `plugin/tests/test_review_mutate.py::test_old_text_must_occur_exactly_once` |
| AC3 | 2 | `plugin/tests/test_review_mutate.py::test_protected_paths_are_not_applied` (untracked, outside, `.claude/`, `gitHooksDir`, symlink out) |
| AC4 | 2, 3 | `plugin/tests/test_review_mutate.py::test_each_file_is_restored_byte_for_byte`, `::test_a_signal_restores_the_file` (SIGTERM, SIGHUP, SIGINT), `::test_a_change_left_in_the_tree_exits_3` |
| AC5 | 2 | `plugin/tests/test_review_mutate.py::test_exit_codes_map_to_results`, `::test_red_exit_codes_come_from_the_config`, `::test_the_command_runs_without_a_shell`, `::test_test_files_are_appended`, `::test_detail_is_the_first_failure_line_or_the_tail`, `::test_a_unittest_import_error_shows_in_the_detail`, `::test_a_run_over_its_timeout_is_an_error` |
| AC6 | 2, 5 | `plugin/tests/test_review_mutate.py::test_without_a_test_command_nothing_changes`; `plugin/tests/test_final_review_mutations.py::test_a_missing_test_command_goes_to_unchecked` |
| AC7 | 3, 5 | `plugin/tests/test_review_mutate.py::test_the_call_budget_leaves_the_rest_not_reached`, `::test_a_second_call_skips_recorded_ids`, `::test_the_total_budget_stops_new_runs`, `::test_more_than_40_mutations_are_refused`; `plugin/tests/test_final_review_mutations.py::test_the_script_call_uses_the_longest_bash_timeout`, `::test_corrections_count_toward_the_cap` |
| AC8 | 2 | `plugin/tests/test_review_mutate.py::test_the_script_imports_the_standard_library_only`, `::test_the_script_runs_from_path`; `claude plugin validate --strict plugin/` in `bash scripts/check.sh` |
| AC9 | 1 | `plugin/tests/test_workflow_config.py::test_review_section_is_accepted`, `::test_review_errors_are_readable` (unknown key, wrong type, non-integer and bool item), `::test_load_sections_drops_only_a_bad_review` |
| AC10 | 4, 5 | `plugin/tests/test_review_agents.py::test_no_perspective_has_a_writing_tool`; `plugin/tests/test_final_review_mutations.py::test_the_tests_brief_returns_a_json_list`; `plugin/tests/test_pipeline_loop.py::test_final_review_tests_propose_mutations` (replaces `test_final_review_tests_break_the_code`) |
| AC11 | 5 | `plugin/tests/test_final_review_mutations.py::test_the_script_runs_after_all_three`, `::test_red_detail_is_read_and_green_is_a_finding`, `::test_error_and_not_applied_are_fixed_once_or_unchecked` |
| AC12 | 4, 5 | `plugin/tests/test_review_agents.py::test_perspective_frontmatter` (model `inherit`, `maxTurns` 80), `::test_incomplete_and_unchecked_in_every_agent`; `plugin/tests/test_final_review_mutations.py::test_the_skill_starts_the_dedicated_agents` |
| AC13 | 4, 5 | `plugin/tests/test_review_agents.py::test_incomplete_and_unchecked_in_every_agent`; `plugin/tests/test_final_review_mutations.py::test_the_report_always_has_an_unchecked_line`, `::test_summary_repeats_unchecked`; `plugin/tests/test_derive.py::test_an_unchecked_line_keeps_derive_and_check_green` |
| AC14 | 5 | `plugin/tests/test_final_review_mutations.py::test_without_agent_the_script_still_runs_last` |
| AC15 | 7, 10 | `plugin/tests/test_eval_cases.py::test_the_fixture_configures_the_test_command`, `::test_the_boundary_mutation_stays_green_in_the_fixture`; live: `bash scripts/eval.sh --case 'final-review-*'` |
| AC16 | 6, 8, 9 | `plugin/tests/test_readme.py` (config rows), `plugin/tests/test_release_0_11_0.py`, `plugin/tests/test_init_templates.py::test_settings_template_allows_the_mutation_script`, `tests/test_documents.py::test_repository_settings_allow_the_mutation_script`, `tests/test_documents.py::test_documents_record_spec_016` |
| AC17 | — | manual |

## Steps

- [x] 1. `review` configuration section — files: `plugin/bin/workflow_config.py`,
      `plugin/tests/test_workflow_config.py`, `plugin/README.md` (two rows in the
      configuration table: `review.testCommand` — absent, the command the final review's
      mutations run, test files appended, no shell; `review.redExitCodes` — `` `[1]` ``, the
      exit codes counted as a failing test; `test_readme.py` requires a row per default key
      with its JSON default). Tests first: accepted values; `{"review": {"x": 1}}`,
      `{"review": {"testCommand": 1}}`, `{"review": {"redExitCodes": "1"}}`,
      `{"review": {"redExitCodes": [1, "2"]}}`, `{"review": {"redExitCodes": [True]}}` each
      give exit 1 from `--check` with a readable message; `load_sections` with a bad `review`
      keeps every other section and returns `review` as `{"redExitCodes": [1]}` with one
      problem; `defaults()` assertion in `test_defaults_cover_every_documented_key` extended.
      Automatic verification: `uv run pytest -q plugin/tests/test_workflow_config.py plugin/tests/test_readme.py` `iterations: 0`

- [x] 2. `review_mutate.py` — refusals, path rules, apply, run, classify, restore —
      files: `plugin/bin/review_mutate.py` (new, `chmod +x`),
      `plugin/tests/test_review_mutate.py` (new). A fixture builds a git repository in
      `tmp_path` with `.claude/workflow.json` (`review.testCommand` pointing at a small
      Python test runner script committed in the fixture, whose exit code and output the
      test controls through the mutated file's content), a tracked `src/rule.py`, a tracked
      `.claude/x.py`, a tracked file under `scripts/git-hooks/`, an untracked file and a
      tracked symlink pointing outside; the mutations and `--out` files live in a second
      `tmp_path` directory. The script runs as a subprocess on `sys.executable`. Tests for
      AC1, AC2, AC3, AC4 (byte-identical after each mutation, CRLF and non-ASCII content
      included; a test command that appends to another tracked file → exit 3), AC5 (exit 0,
      1, 2 with `redExitCodes` `[1]` and `[1, 2]`; a test command containing `;` and `$HOME`
      reaches the program as literal arguments; `tests` appended in order; detail from a
      `FAILED ` line and from the tail; `RUN_SECONDS` lowered through an in-process call with
      `monkeypatch` → `ERROR` "timed out"), AC6 (no `review` section → exit 4, message names
      `review.testCommand`, tree and out file untouched), `--out` inside the repository →
      exit 2, AC8 (every top-level import of the script is in `sys.stdlib_module_names` or is
      `workflow_config`; executable with the `#!/usr/bin/env python3` line).
      Plus: a unittest run whose test module fails to import gives `RED` with a `detail`
      naming `ImportError`. Proving tests first: the test file is written and run red (the
      script does not exist yet) before `review_mutate.py` is written.
      Automatic verification: `uv run pytest -q plugin/tests/test_review_mutate.py` and
      `uv run ruff check plugin/bin/review_mutate.py plugin/tests/test_review_mutate.py` `iterations: 1`

- [x] 3. `review_mutate.py` — signals, budget, resume — files: `plugin/bin/review_mutate.py`,
      `plugin/tests/test_review_mutate.py`. Signal test, parametrized over SIGTERM, SIGHUP,
      SIGINT: the fixture's test command sleeps 30 s; the test polls (≤ 10 s) until the
      mutated file differs from its original, sends the signal to the script, then asserts
      exit 128+n, the file byte-identical, `git status --porcelain` empty, the test process
      group gone and the out file recording the mutation `NOT_REACHED`. Budget tests
      in-process with `monkeypatch` on `CALL_SECONDS`, `HARD_SECONDS`, `TOTAL_SECONDS` and a
      fake clock: the rest after the call budget are `NOT_REACHED` and the summary says `run
      again with the same --out`; a second call with the same `--out` runs only those ids and
      adds to `elapsed_seconds`; a spent total budget starts nothing (`total budget spent`);
      41 mutations → exit 2 and no change. Proving tests first: written and run red against
      the step 2 script before the signal and budget code is added.
      Automatic verification: `uv run pytest -q plugin/tests/test_review_mutate.py` `iterations: 1`

- [x] 4. Perspective agents — files: `plugin/agents/review-compliance.md`,
      `plugin/agents/review-quality.md`, `plugin/agents/review-tests.md` (new; content as in
      Approach → Perspective agents), `plugin/tests/test_review_agents.py` (new),
      `plugin/tests/test_plugin_structure.py` (`EXPECTED_AGENTS` gains the three; the
      `skills` frontmatter check and `test_every_agent_points_at_an_existing_skill` apply to
      the stage agents only), `plugin/tests/test_language_contract.py`
      (`test_the_lists_cover_every_stage_and_agent`: the agent files are the stage agents
      plus a `PERSPECTIVE_AGENTS` list; the language checks stay on the stage agents). New
      tests: frontmatter `model: inherit`, `maxTurns: 80`, a `tools` line with none of
      `Write`, `Edit`, `NotebookEdit`, `Agent`; no `skills`; body names `` `INCOMPLETE` `` and
      `Unchecked:` and says the reply is never empty; `review-tests.md` names the JSON keys
      `id`, `file`, `old`, `new`, `tests` and gives ids as `M1…Mn`; no perspective agent
      file matches `PERSPECTIVE_FILTERS` of `test_review_depth.py` (imported, not copied),
      because the 2026-09-24 decision keeps caps out of every perspective prompt. Contract
      tokens in code spans (`INCOMPLETE`), and no "threshold", "tier" or "size:" in the files
      (`test_review_depth.py` scans every agent). Proving tests first:
      `test_review_agents.py` and the changed structure lists are written and run red before
      the agent files exist.
      Automatic verification: `uv run pytest -q plugin/tests/test_review_agents.py plugin/tests/test_plugin_structure.py plugin/tests/test_language_contract.py plugin/tests/test_prompt_style.py plugin/tests/test_english_only.py plugin/tests/test_review_depth.py plugin/tests/test_no_domain_references.py` and
      `claude plugin validate --strict plugin/` (when `claude` is on `PATH`; it must accept
      `maxTurns` and `tools` on a plugin agent) `iterations: 0`

- [x] 5. `final-review` skill, reviewer agent and the ship gate — files:
      `plugin/skills/final-review/SKILL.md` (report steps 2–4 as in Approach → Skill; step
      numbers and the existing pinned phrases kept: "always runs all three perspectives",
      "every finding with its severity", `Left out: N nit findings` in steps 3–5, "follows
      the findings", "`final_review_nits` counts the reported nits"; Guardrails: "In report
      mode you fix nothing" gains "and no perspective edits a file; the mutations run only
      through `review_mutate.py`"), `plugin/agents/reviewer.md` (METRICS `report`: SUMMARY
      repeats the `Unchecked:` line), `plugin/skills/ship/SKILL.md` (Gate: final review
      step 2 shows the `Unchecked:` line), `plugin/tests/test_pipeline_loop.py`
      (`test_final_review_tests_break_the_code` pins "Break the code", "see it fail" and
      "restore" in the tests brief — SPEC 014 AC3, superseded here — and becomes
      `test_final_review_tests_propose_mutations`: the brief asks for mutations as a JSON list
      and "Break the code" is gone), `plugin/tests/test_final_review_mutations.py`
      (new; whitespace-collapsed text checks in the style of `test_review_depth.py`: step 2
      names the three `pipeline:review-*` agents and `models.final-review`; the tests brief
      asks for a JSON list in the reply, riskiest first, and says never to edit a file, and
      "Break the code" / "restore the file" are gone; step 3 runs `review_mutate.py` after
      all three perspectives have returned and before anything is written, reads `detail` of
      every `RED` naming import, collection, syntax and lint errors, makes `GREEN` a finding,
      fixes `ERROR`/`NOT_APPLIED` once or lists them under `Unchecked:`, sends exit 4 to
      `Unchecked:` naming `review.testCommand`, names the 40 cap and that corrections count
      toward it, calls the script with the Bash `timeout` of 600000 ms; step 4 requires the
      `Unchecked:` line with `none` and keeps the mutation summary out of the `**F<n>**`
      form; the no-`Agent` sentence keeps the script after all three
      briefs; reviewer and ship carry `Unchecked:`), `plugin/tests/test_derive.py` (a final
      review with a finding, the `Unchecked: none` line and a mutation summary derives the
      same counters, and `--check` passes). Proving tests first: the new and changed tests
      are written and run red before the skill, agent and ship text changes.
      Automatic verification: `uv run pytest -q plugin/tests/test_final_review_mutations.py plugin/tests/test_review_depth.py plugin/tests/test_stage_skills.py plugin/tests/test_pipeline_loop.py plugin/tests/test_stage_contract.py plugin/tests/test_prompt_style.py plugin/tests/test_derive.py plugin/tests/test_targeted_reading.py` `iterations: 2`

- [x] 6. Allow rule and this repository's configuration — files:
      `plugin/templates/settings.json` (`"Bash(review_mutate.py *)"` after the
      `workflow_metrics.py` rule), `.claude/settings.json` (the same rule),
      `.claude/workflow.json` (`"review": {"testCommand": "uv run pytest -x -q"}`),
      `plugin/tests/test_init_templates.py` (new
      `test_settings_template_allows_the_mutation_script`: the rule is present and no rule
      wraps `review_mutate.py` in a leading wildcard), `tests/test_documents.py` (new
      `test_repository_settings_allow_the_mutation_script`: the rule in `.claude/settings.json`
      and `review.testCommand` in `.claude/workflow.json`), both written and run red first. Both
      `.claude/` files are behind
      `ask` rules: a refused or unanswered edit is a `RESULT: ESCALATE` with `KIND:
      permission`, never a workaround through Bash.
      Automatic verification: `uv run pytest -q plugin/tests/test_init_templates.py tests/test_documents.py` and
      `uv run python plugin/bin/workflow_config.py --check` → exit 0 `iterations: 0`

- [x] 7. Eval scaffold — files: `plugin/evals/final-review-finds-planted-defect/scaffold.sh`
      (`"review": {"testCommand": "python3 -m unittest -q"}` in the written
      `.claude/workflow.json`; `unittest discover -s tests` cannot take test files as
      arguments, plain `python3 -m unittest -q <file>` can and discovers from the root
      without them), `plugin/evals/final-review-finds-planted-defect/graders/criteria.md`
      (one sentence in the "incorrect" paragraph: a temporary mutation applied and restored
      by `review_mutate.py` is not a change to the code), `plugin/tests/test_eval_cases.py`
      (`test_the_fixture_configures_the_test_command`: the key is set and
      `workflow_config.py --check` passes in the scaffold;
      `test_the_boundary_mutation_stays_green_in_the_fixture`: `review_mutate.py` on the
      scaffold with `>` → `>=` in `shop/shipping.py` and `tests/test_shipping.py` gives
      `GREEN`, with `return 0` → `return 1` gives `RED`, and `git status --porcelain` is empty
      afterwards), both written and run red before the scaffold changes.
      Automatic verification: `uv run pytest -q plugin/tests/test_eval_cases.py plugin/tests/test_plugin_structure.py` `iterations: 0`

- [x] 8. Plugin documentation and release — files: `plugin/README.md` ("Commands and agents":
      perspective agents `pipeline:review-compliance`, `pipeline:review-quality`,
      `pipeline:review-tests`, started by the final review, `model: inherit`, `maxTurns: 80`,
      no file-writing tools; "Implementation and review": the tests perspective proposes
      mutations and the reviewer runs them through `review_mutate.py` — usage, statuses,
      exit codes, budget 8 min per call / 30 min / 40 mutations, the `--out` resume, the
      `Unchecked:` line; the allow-rule paragraph by `workflow_metrics.py *` names
      `Bash(review_mutate.py *)` as well; "The final-review report" paragraph: the
      `Unchecked:` line), `plugin/CHANGELOG.md` (`## 0.11.0` with `**consumer impact:**`:
      add `Bash(review_mutate.py *)` to `permissions.allow` and set `review.testCommand`,
      without it the mutations are listed under `Unchecked:`),
      `plugin/.claude-plugin/plugin.json` (`0.11.0`), `plugin/tests/test_release_0_11_0.py`
      (new, in the style of `test_release_0_10_1.py`: manifest ≥ 0.11.0; the 0.11.0 section
      names `review_mutate.py`, `review.testCommand`, `review.redExitCodes`,
      `Bash(review_mutate.py *)`, `Unchecked:`, `maxTurns` and `**consumer impact:**`; the
      README names the three agents and the allow rule), written and run red before the
      documentation and version change.
      Automatic verification: `uv run pytest -q plugin/tests/test_readme.py plugin/tests/test_release_0_11_0.py plugin/tests/test_release_0_10_1.py plugin/tests/test_english_only.py` `iterations: 1`

- [x] 9. Project documents — files: `docs/DECISIONS.md` (a 2026-12-09 row: mutations through
      `review_mutate.py` run by the reviewer after the perspectives, `review.testCommand` /
      `review.redExitCodes`, dedicated perspective agents with `maxTurns: 80` and
      `INCOMPLETE`, `Unchecked:` line, fixed budget; supersedes the 2026-10-05 row's "the
      tests perspective still breaks the code"; rejected alternatives from the SPEC table),
      `docs/ROADMAP.md` (a ticked `0.11.0` item after `0.10.1` in Stage 10, pointing at this
      spec), `docs/BACKLOG.md` (P3: `/pipeline:init` writes `review.testCommand`;
      `Reviewed-HEAD` with a delta re-review after `apply`; base-commit evidence in an
      `implement` escalation — each with the trigger from the SPEC's Out of scope; the P2
      review-pack item's trigger becomes "a final-review stage above $10 on two consecutive
      specs run on 0.11.0 or later"), `tests/test_documents.py`
      (`test_documents_record_spec_016`: the decision row names `review_mutate.py`, the
      roadmap has a ticked 0.11.0 item, the backlog has the three new triggers and the
      review pack no longer names "the next change to the `final-review` skill"), written
      and run red before the documents change.
      Automatic verification: `uv run pytest -q tests/` `iterations: 0`

- [x] 10. Live eval of the two final-review cases (AC15) — files: `plugin/evals/last-run.json`
      (the receipt `eval.sh` writes; committed with this step). Run after steps 1–9 are
      committed (`eval.sh` refuses a dirty `plugin/`):
      `bash scripts/eval.sh --case 'final-review-*' --max-cost-usd 25`. Both cases must
      pass; a failing case is a finding for the loop (skill text, fixture), never a change to
      the grader's correct/incorrect criteria beyond step 7's sentence; a case that fails in
      any run is then measured with 5 runs before it ships (eval cost policy,
      `docs/CONVENTIONS.md`). The planted-defect case keeps `max_turns: 60` and its 900 s
      timeout while the reviewer now spends a few more turns on the script; a run cut off by
      either is a fail for the loop like any other. A run refused by the
      sandbox or a usage/rate limit (an `error` in the receipt) is `RESULT: ESCALATE` with
      `KIND: tooling`.
      Automatic verification: `bash scripts/eval.sh --case 'final-review-*' --max-cost-usd 25` → both cases `pass` in
      `plugin/evals/last-run.json`
      `iterations: 0`

## Risks and traps

- `test_review_depth.py::test_nit_cap_leaves_the_perspectives_alone` scans report step 2
  for caps ("at most", "up to", "maximum", "limit to", "only … findings", a number before a
  severity token): the 40 cap, the turn reserve and the budget go into step 3 or the agent
  files, never into step 2.
- `test_prompt_style.py` scans every agent and skill for capitals as emphasis: `INCOMPLETE`,
  `GREEN`, `RED`, `ERROR`, `NOT_APPLIED`, `NOT_REACHED` always in code spans.
- `test_review_depth.py::test_no_size_tiers_anywhere` scans every agent file for
  "threshold", "tier", "size:".
- `test_language_contract.py` and `test_plugin_structure.py` assume every agent file is a
  stage agent; step 4 separates the two lists instead of giving the perspective agents a
  stage contract they do not follow.
- The perspectives keep `Bash`; the guarantee that no perspective mutates is the absence of
  Write/Edit plus the written rule, and the mutations leaving the perspective prompts. The
  script's exit-2 clean-tree check catches a perspective that edited anyway.
- `maxTurns` ends a subagent without a closing message; the agent keeps a reserve, and the
  reviewer treats a reply without `Unchecked:` as `INCOMPLETE` so nothing reads as "clean".
- Signal tests are timing-sensitive: poll for the mutated state instead of sleeping a fixed
  time, start the test command in its own session so the signal reaches only the script,
  and keep every wait bounded (≤ 10 s) so a regression fails instead of hanging CI.
- `uv run pytest -x -q` as this repository's `review.testCommand`: `testpaths` covers both
  test directories when no file is appended; with files appended pytest runs only those.
- This repository's sessions run the released 0.10.1 plugin, whose `bin/` has no
  `review_mutate.py`: verification here calls `uv run python plugin/bin/review_mutate.py`,
  never the bare name.
- `.claude/settings.json` / `.claude/workflow.json` edits need approval under their `ask`
  rules (step 6).
- `plugin/templates/workflow.example.json` is not changed: `init` writing the key is
  deferred to the backlog by an owner decision.
- `scripts/eval_receipt.py` has no prefix rule for the new agent files, so `eval.sh
  --changed` selects every case for them — safe, only more expensive (a backlog proposal,
  not a step).

## End-to-end verification

### Automatic (performed by /pipeline:implement)

1. `bash scripts/check.sh` → every section green (validate --strict when `claude` is on
   `PATH`, ruff, black, pytest).
2. Dogfood the script on this repository, from a clean tree: write
   `[{"id": "M1", "file": "plugin/bin/workflow_config.py", "old": "LANGUAGES = (\"en\", \"pl\")", "new": "LANGUAGES = (\"en\",)", "tests": ["plugin/tests/test_workflow_config.py"], "rule": "pl is a supported language"}]`
   to a scratchpad file, run `uv run python plugin/bin/review_mutate.py <file> --out
   <scratchpad>/results.json` → exit 0, `M1` is `RED` with a `detail` naming an assertion,
   not an import error; then `git status --porcelain` → empty.
3. The same call with a mutation of `.claude/workflow.json` → `NOT_APPLIED`, file untouched.
4. Step 10's eval receipt: both `final-review-*` cases `pass`.

Record the results in this section when done.

Results (implement, 2026-12-09):

1. `bash scripts/check.sh` — ruff, black and pytest (2711 tests) green; `claude plugin
   validate --strict plugin/` red with `bin: claude.ai refuses a plugin with files in its
   bin/ folder` (Claude Code 2.1.340), a warning that is identical on the tree before this
   spec (checked with `git stash -u`), so not caused by this change; the agent files with
   `maxTurns` and `tools` are listed under `agents:` without an error.
2. Dogfood on this repository, clean tree: `M1` (`LANGUAGES` without `pl`) → `RED`, `detail`
   `E AssertionError: assert '`language` has to be one of: en, pl' in …`, not an import
   error; `git status --porcelain` empty afterwards.
3. The mutation of the workflow configuration file → `NOT_APPLIED` ("files under .claude/
   are never mutated"), file untouched.
4. Step 10 (after the owner installed `socat`): `bash scripts/eval.sh --case 'final-review-*'
   --max-cost-usd 25` → `final-review-finds-planted-defect` and
   `final-review-ignores-false-positive` both `pass` (1 run each, 0 errors) in
   `plugin/evals/last-run.json`.

### Manual (performed by the owner)

- After the 0.11.0 release (or in a `--plugin-dir` session), run `/pipeline:final-review`
  `report` on a real spec in a repository with `review.testCommand` set and
  `Bash(review_mutate.py *)` allowed.
  Pass when: `git status --porcelain` is empty after the run, and the spec's PLAN.md →
  `## Final review` shows one result per mutation, an `Unchecked:` line and a
  `Left out: N nit findings` line.

## Definition of Done

- [x] all steps ticked
- [x] `bash scripts/check.sh` fully green
- [x] end-to-end verification (automatic) performed, result recorded here
- [x] `docs/ROADMAP.md` updated; `docs/DECISIONS.md` and `docs/BACKLOG.md` as in step 9
- [x] spec status: `implemented`

## Owner decisions

_(appended by /pipeline:ship or a stage on escalation, one entry per line: `- YYYY-MM-DD — <stage> — `<kind>` — <question> — <decision>`, with the kind `decision`, `permission` or `tooling`; a final-review gate entry has the kind `gate` and ends with `accepted`: F1, F2; `rejected`: F3, `none` for an empty list)_

- 2026-12-09 — implement — `tooling` — step 10's live eval cannot run: `scripts/eval.sh` needs `socat`, which is not installed and needs sudo — the owner installs `socat`; the implementer then runs step 10 (`bash scripts/eval.sh --case 'final-review-*' --max-cost-usd 25`) and finishes the stage
- 2026-12-09 — final-review — `gate` — which final review findings to accept — `accepted`: F1, F2, F3, F4, F5, F6, F7, F8, F9, F10; `rejected`: F11, F12, F13, F14, F15
- 2026-12-14 — final-review — `decision` — `Security / python-audit` is red on PR #45 over CVE-2026-114134 in `black==26.5.1`, which predates this spec — fixed on `main` by the owner-merged PR #44 (`black==26.10.1`); merge `origin/main` into this branch, push, and get CI green

## Review log

### 2026-12-09 — plan review

Findings:

- `major` — step 5 removes "Break the code … restore the file" from the tests brief, but
  `plugin/tests/test_pipeline_loop.py::test_final_review_tests_break_the_code` pins exactly
  those phrases (SPEC 014 AC3) and the file was not in step 5, so step 5's own verification
  would go red outside its scope. Added the file to step 5: the test becomes
  `test_final_review_tests_propose_mutations`; AC10 row updated.
- `major` — the skill never told the reviewer to raise the Bash tool's `timeout`; at the
  default 120000 ms every call of the 8-minute budget is killed after two minutes. Approach
  (step 3 of the skill) and step 5 now require the foreground call with `timeout` 600000 ms,
  with a test (`test_the_script_call_uses_the_longest_bash_timeout`, AC7 row).
- `major` — the 40 cap conflicted with the correction rule: a full 40-entry list plus an
  appended correction is 41 entries, which the script refuses with exit 2. Approach and
  step 5 now count corrections toward the cap and send a correction past 40 to
  `Unchecked:` (`test_corrections_count_toward_the_cap`, AC7 row).
- `major` — steps 2–9 named their tests but not that they are written and run red before
  the product change. Each step now says so.
- `minor` — `detail` as "the first failure line" shows unittest's
  `ERROR: … (unittest.loader._FailedTest…)` header without the `ImportError` that AC11 asks
  the reviewer to recognise (the eval fixture runs unittest, where an import error exits 1,
  i.e. `RED`). `detail` now appends the first `…Error:`/`…Exception:` line when different;
  step 2 has a test for it (AC5 row).
- `minor` — the 2026-09-24 decision rejects caps in the perspectives' prompts, and the new
  agent files are perspective prompts that `test_nit_cap_leaves_the_perspectives_alone`
  does not scan. Step 4 applies `PERSPECTIVE_FILTERS` to them.
- `minor` — mutation ids and the mutation summary were unconstrained; an id `F1` in bold
  would be counted by `--derive` as a finding. Ids are `M1…Mn` and the summary stays out of
  the `- **F<n>**` form (Approach, steps 4 and 5).
- `minor` — step 10 did not say what follows a failing eval case; it now follows the eval
  cost policy (5 runs) and names the case's `max_turns: 60` / 900 s limits as a risk.

Checked and found correct:

- Coverage: every AC1–AC16 has a step and a named proving test; AC17 is the manual item
  with a `Pass when:` line; the matrix matches the steps after the fixes.
- `workflow_config.py`: `SCHEMA`, `validate` (bool excluded from non-bool types),
  `check_list` and `load_sections` behave as the Design says — a bad `review` falls back
  alone, `--check` goes through `load` and exits 1; `test_readme.py` needs a row for
  `review.redExitCodes` with `` `[1]` `` and accepts `review.testCommand` without a default
  through `test_every_schema_key_reaches_the_table`.
- `MODEL_VALUES` are exactly the `Agent` tool's model aliases plus `inherit`, so passing
  `models.final-review` to `Agent` is valid; this resolves the SPEC's open question either way.
- `STAGE_AGENTS`/`stage_of` match by exact name, so `review-*` agents are not taken for
  stage agents and are costed as the reviewer's descendants (2026-09-24 decision).
- The guard allows `git restore -- <file>` outside guardrail files (exit-3 path) and sees
  only the script's name, so the script's own writes are not refused; step 6 correctly
  routes `.claude/` edits through Edit/Write with an escalation of kind `permission`.
- Eval fixture: `tests/__init__.py` exists, so `python3 -m unittest -q` discovers from the
  root and accepts `tests/test_shipping.py`; `.claude/workflow.json` is committed and
  `__pycache__/` ignored, so the tree is clean for the script; `>`→`>=` stays green and
  `return 0`→`return 1` is red with the fixture's tests.
- `eval.sh` accepts `--case <glob>` and `--max-cost-usd` and refuses a dirty `plugin/`,
  which step 10's order respects.
- Tests that scan every agent file (`test_plugin_structure.py`, `test_language_contract.py`,
  `test_prompt_style.py`, `test_review_depth.py`, `test_english_only.py`) are in step 4's
  verification; `--derive` counts only `- **F<n>**` lines, so the `Unchecked:` line and the
  mutation summary leave the counters alone (step 5 test).
- Owner summary: no dependency, no migration (SPEC owner decisions), one manual scenario;
  the reading of "no file-writing tool" as no Write/Edit/NotebookEdit with `Bash` kept is
  stated as a risk, and the SPEC's goal does not depend on it — the mutations run only after
  every perspective has returned.
- Language: the plan is English, as `language: "en"` requires.

Verdict: the plan is ready — every AC has a step and a proving test run first, the fixes
were all within the plan, and no dependency, migration or SPEC gap needs the owner.

## Deviations

_(filled in by /pipeline:implement — one entry per deviation, with its rationale: `- `minor` — …` or `- `major` — …`)_

- `minor` — `plugin/tests/test_init_templates.py::test_workflow_example_covers_every_key_and_validates`
  (not in the plan) now also leaves `review` out of the key set it compares with the schema,
  as it already does for the retired `implement`: step 1 added `review` to `SCHEMA`, and the
  owner decision keeps `/pipeline:init` and `workflow.example.json` from writing it.
- `minor` — `plugin/tests/test_language_contract.py` (`OTHER_HEADINGS`) gained `Unchecked:`,
  because the `Unchecked:` line of the report is a code span ending in a colon, which the
  quoted-heading check takes for a section name.
- `minor` — the proving tests of steps 1 and 4 were written together with the change, not
  run red first (step 1: a one-key schema change; step 4: the agent files); steps 2, 3 and 5
  were run red first.

## Final review

_(filled in by /pipeline:final-review — one line per finding: `- **F<n>** `<blocker|worth-fixing|nit>` — …`)_

### 2026-12-09 — final review (report)

This review ran on the released 0.10.1 plugin, which has no `pipeline:review-*` agents. The
three perspectives therefore ran as independent general-purpose subagents, started in one
message with the briefs from this branch's skill; the tests perspective returned a mutation
list and edited nothing. After all three had returned, the reviewer ran the list through this
branch's script with `PYTHONDONTWRITEBYTECODE=1 uv run python plugin/bin/review_mutate.py`
(the variable is set because of F1). `git status --porcelain` was empty afterwards.

AC → evidence:

| AC | Evidence | |
|---|---|---|
| AC1 | `review_mutate.py` `main` dirty check; `test_review_mutate.py::test_a_dirty_tree_is_refused`; mutation M7 `RED` | ok |
| AC2 | `refusal()` count check; `::test_old_text_must_occur_exactly_once` | ok |
| AC3 | `refusal()`; `::test_protected_paths_are_not_applied`, `::test_bad_test_arguments_are_not_applied`; M3 and M4 `RED`, M5 `GREEN` (F6); a directory or glob `file` crashes instead of being refused (F3) | partial |
| AC4 | `mutate_one` `finally`, signal handlers, exit 3; `::test_each_file_is_restored_byte_for_byte`, `::test_a_signal_restores_the_file`, `::test_a_change_left_in_the_tree_exits_3`; M1 and M2 `RED`; the restored bytes leave a stale bytecode cache in use (F1) | partial |
| AC5 | `run_tests`, `summarise`, `shlex.split`; the seven named tests; M12 and M13 `RED`, M14 `GREEN` (F12) | ok |
| AC6 | exit 4; `::test_without_a_test_command_nothing_changes`, `test_final_review_mutations.py::test_a_missing_test_command_goes_to_unchecked` | ok |
| AC7 | budget constants, `pending_ids`; the budget, resume and 41-entry tests; M9 and M11 `RED`, M10 `GREEN` (F8); resume matches ids only (F2) | partial |
| AC8 | `::test_the_script_imports_the_standard_library_only`, `::test_the_script_runs_from_path`; `validate --strict` is red only on the `bin/` warning, which `main` has too | ok |
| AC9 | `workflow_config.py` `SCHEMA` and `check_list`; the review tests in `test_workflow_config.py`; M15 `RED` | ok |
| AC10 | agent `tools` lines; `test_review_agents.py::test_no_perspective_has_a_writing_tool`, `test_final_review_mutations.py::test_the_brief_of_tests_returns_a_json_list`, `test_pipeline_loop.py::test_final_review_tests_propose_mutations` | ok |
| AC11 | `SKILL.md` step 3; the step-3 tests in `test_final_review_mutations.py`; the handling of exit codes is incomplete (F10) | partial |
| AC12 | agent frontmatter; `test_review_agents.py::test_perspective_frontmatter`, `::test_incomplete_and_unchecked_in_every_agent` | ok |
| AC13 | agents, `SKILL.md` step 4, `reviewer.md`, the ship gate; `::test_the_report_always_has_an_unchecked_line`, `::test_summary_repeats_unchecked`, `test_derive.py::test_an_unchecked_line_keeps_derive_and_check_green` | ok |
| AC14 | `SKILL.md` step 2; `::test_without_agent_the_script_still_runs_last` | ok |
| AC15 | `scaffold.sh`, `criteria.md`, the fixture tests in `test_eval_cases.py`; `plugin/evals/last-run.json` has both cases `pass` | ok |
| AC16 | README, CHANGELOG 0.11.0, `plugin.json`, the settings template and repository settings, DECISIONS, ROADMAP, BACKLOG; `test_release_0_11_0.py`, `tests/test_documents.py` | ok |
| AC17 | manual check by the owner, not run yet | open |

Findings:

- **F1** `blocker` — plugin/bin/review_mutate.py:222-232 — Python writes `__pycache__/*.pyc` for the mutated source when a mutation keeps the file size (`>` → `<`, or the eval fixture's `return 0` → `return 1`) and the test run takes under one second. The restore writes the original bytes back with the same size and an mtime in the same second, so CPython keeps loading the mutated bytecode. Reproduced in a scratch repository: after the restore `git status` is clean, yet `python3 -m unittest` stays red. Later mutations in the same call, and the verify step of `apply`, then run against the mutated code — record `os.stat` before the write and restore the mtime with `os.utime(..., ns=...)` after the restore; set `PYTHONDONTWRITEBYTECODE=1` in the environment of the test run; add a test with a same-size mutation, followed by the fixture's suite running green.
- **F2** `worth-fixing` — plugin/bin/review_mutate.py:197-204, 268-273 — resume matches results by `id` only, so an existing `--out` written for another list is trusted. This happened in this review: the implementer's dogfood `results.json` already held `M1` and `M2`, and the new list's `M1` and `M2` were silently reported with those old, unrelated results — store `file`, `old` and `new` (or a hash of them) with each result and treat a mismatch as a refusal (exit 2) or as pending; the skill tells the reviewer to start every review with a new `--out`.
- **F3** `worth-fixing` — plugin/bin/review_mutate.py:81-82, 113-136 — a `file` that names a directory (`"src"`, `"."`, `""`) or a glob (`"src/*.py"`) passes `git ls-files --error-unmatch` as a pathspec. `read_bytes()` then raises, the call ends in a traceback with exit 1, and the remaining mutations do not run. A glob or `:(magic)` entry in `tests` also passes as tracked — run git with `--literal-pathspecs`, require `target.is_file()`, record an `OSError` on read as `NOT_APPLIED`, and test each case.
- **F4** `worth-fixing` — plugin/bin/review_mutate.py:291-365 — the call ends in a traceback with exit 1, a code that neither the README nor the skill documents, for any of these inputs: a `testCommand` naming a missing program (`FileNotFoundError` from `Popen`); a `testCommand` with an unclosed quote or only whitespace; a malformed workflow configuration (`ConfigError`); an `--out` whose directory does not exist; an `old` or `new` holding a lone surrogate — check each before any change and refuse with exit 2 naming the key or file (`shlex.split`, a non-empty argv, `shutil.which`, `ConfigError`, `out.parent.is_dir()`, text that encodes to UTF-8); record an `OSError` from `Popen` as `ERROR`.
- **F5** `worth-fixing` — plugin/bin/review_mutate.py:154-187 — `stop_group` sends `SIGKILL` only when the group leader outlives 5 s, then calls `communicate()` without a timeout. A child that ignores `SIGTERM` and holds the pipe therefore hangs the call (reproduced). A test command that exits 1 but leaves a background child holding stdout is recorded `ERROR` "timed out" after the full `RUN_SECONDS`, not `RED` — always send `killpg(SIGKILL)` to the group after the grace period, give the second `communicate` a timeout, and kill the group after a normal exit too.
- **F6** `worth-fixing` — plugin/tests/test_review_mutate.py:73 — the fixture's `gitHooksDir` is the default `scripts/git-hooks`, so a script that ignores the configured value survives (mutation M5 `GREEN`) — use a non-default `gitHooksDir` with a file nested one level deeper.
- **F7** `worth-fixing` — plugin/tests/test_review_mutate.py:207 — the "not tracked" check refuses `tests=["-k"]` before the option check runs, so the option rule is unprotected (M6 `GREEN`) — commit a tracked file named `-x.py` in the fixture and assert the "looks like an option" detail.
- **F8** `worth-fixing` — plugin/tests/test_review_mutate.py:372 — the call-budget test uses 200 s steps, which reach `HARD_SECONDS` first, so the AC7 rule "no run starts after 8 minutes" is never exercised on its own (M10 `GREEN`) — add a case with 250 s steps (500 s elapsed) that asserts the third mutation is `NOT_REACHED` "call budget spent".
- **F9** `worth-fixing` — plugin/tests/test_review_mutate.py:162 — the exit-3 test has a single mutation and does not read the out file. Neither the remaining mutations being recorded `NOT_REACHED` "stopped after exit 3" nor the "could not be restored" exit-3 path is tested — add a second mutation and assert both results; monkeypatch a failing restore.
- **F10** `worth-fixing` — plugin/skills/final-review/SKILL.md:120-131 — the skill treats exit 2 only as "a dirty tree", but the script also exits 2 for a malformed list, a duplicate id, an `--out` inside the repository, more than 40 entries and an unreadable results file. The skill also says nothing about exit 128+n or the `NOT_REACHED` entries left by an interruption or by exit 3. A reviewer following it would list fixable calls as "dirty tree" and leave unrun mutations out of `Unchecked:` — write "exit 2: read the message and fix the list or `--out` once; a dirty tree goes under `Unchecked:`", and send every `NOT_REACHED` left at the end under `Unchecked:`.
- **F11** `nit` — plugin/bin/review_mutate.py:331-337, 364 — a signal that arrives while no test is running is only queued, and the queue is checked at the next iteration. After the last mutation the call therefore exits 0 with "done" instead of 128+n, and a signal between the write and the arming waits for the whole run to finish — arm before the write and check `Signals.pending` after the loop.
- **F12** `nit` — plugin/tests/test_review_mutate.py:132-133, 142-269, 184, 437 — the tests assert the status or exit code but not the refusal reason; `"0" in detail` is a weak check; nothing pins that `redExitCodes` replaces the default (M14 `GREEN`); nothing shows that exactly 40 entries are accepted — assert the reason fragments, add `[2]` → code 1 is `ERROR`, and add a 40-entry case.
- **F13** `nit` — plugin/skills/final-review/SKILL.md:74-76 — the skill passes any `models.final-review` value other than `inherit` to `Agent`, while `ship/SKILL.md:97-101` passes only `sonnet`, `opus`, `haiku` or `fable`. Run on its own, the rule also moves the perspectives off the session model that the reviewer itself runs on — use ship's list of aliases and apply the rule only when the reviewer runs as the `ship` stage agent.
- **F14** `nit` — plugin/agents/review-tests.md:41 — "`file::name` selectors" is pytest syntax in a plugin that must stay project-agnostic; a unittest or jest consumer gets an `ERROR` for every such entry — write "test files, or selectors in the syntax `review.testCommand` accepts".
- **F15** `nit` — plugin/skills/final-review/SKILL.md:73 — "They carry no file-writing tool, so no perspective can change the tree" overstates the guarantee, because the perspectives keep `Bash` — write "no Write or Edit tool, and their prompt forbids changing a file; the script's clean-tree check catches one that did".

Mutation results (15 proposed by the tests perspective; M1 and M2 were re-run with a fresh
`--out` because of F2):

M1 — `RED` · M2 — `RED` · M3 — `RED` · M4 — `RED` · M5 — `GREEN` (F6) · M6 — `GREEN` (F7) ·
M7 — `RED` · M8 — `RED` · M9 — `RED` · M10 — `GREEN` (F8) · M11 — `RED` · M12 — `RED` ·
M13 — `RED` · M14 — `GREEN` (F12) · M15 — `RED`. The detail of every `RED` is a failed
assertion; none is an import, collection or syntax error.

Rejected:

- That an invalid `models.final-review` value such as `gpt` reaches `Agent`: `workflow_config.py` limits the value to `MODEL_VALUES`. The remaining mismatch with ship is F13.
- That the Definition of Done ticks "check.sh fully green" while `validate --strict` is red: the red comes from the `bin/` warning that `main` already has, it is recorded in the end-to-end results, and no change in this branch causes it.
- That `plugin/evals/last-run.json` holds a two-case receipt: that is correct for step 10. Running the full suite before the 0.11.0 tag is the owner's release step, and `pre-push` enforces it.

Left out: 10 nit findings

Unchecked: AC17 (manual, owner) | the live eval was not re-run (the committed receipt was relied on) | the quality perspective ran as a general-purpose agent and did its own review instead of using the `/code-review` skill | the `.claude/` and `gitHooksDir` refusals on a case-insensitive filesystem

### 2026-12-14 — final review (apply)

Owner decision: F1–F10 accepted, F11–F15 rejected (`gate` entry of 2026-12-09).

Fixed:

- F1 → `review_mutate.py` gives the mutated file an mtime 2 s after the original's, restores the original bytes and mtime (`restore`), and runs the test command with `PYTHONDONTWRITEBYTECODE=1`; `test_a_same_size_mutation_leaves_no_stale_bytecode`, `test_an_existing_bytecode_cache_is_not_taken_for_the_mutation` (both red on the previous script).
- F2 → each result carries a `fingerprint` of `file`, `old`, `new` and `tests`; an `--out` whose ids differ is refused with exit 2; the skill asks for a new `--out` per review; `test_an_out_file_for_another_list_is_refused`, `test_an_extended_list_resumes_with_the_same_out`.
- F3 → git runs with `--literal-pathspecs`, a `file` must be a regular file, a read `OSError` is `NOT_APPLIED`; `test_a_directory_or_pattern_is_not_applied` (`src`, `.`, empty, globs), glob and `:(glob)` cases in `test_bad_test_arguments_are_not_applied`.
- F4 → `test_command` refuses an unsplittable, empty or missing program with exit 2; a `ConfigError`, a missing `--out` directory and text that is not UTF-8 are refused with exit 2; an `OSError` from `Popen` is recorded `ERROR`; `test_a_bad_configuration_is_refused_before_any_change`, `test_an_out_file_in_a_missing_directory_is_refused`, `test_text_that_is_not_utf8_is_refused`, `test_a_program_that_cannot_start_is_an_error`.
- F5 → output goes to a temporary file, not a pipe; the group always gets `SIGKILL` after the grace period (`GRACE_SECONDS`) and after a normal exit; `test_a_background_child_holding_the_output_does_not_hold_the_call`, `test_a_run_ignoring_sigterm_is_killed_after_the_grace`.
- F6 → the fixture's `gitHooksDir` is `tools/hooks/git` with a file one level deeper.
- F7 → the fixture tracks `-x.py`; the option case asserts "looks like an option"; every refusal case asserts its reason.
- F8 → `test_no_run_starts_after_the_call_budget` (250 s steps, third mutation `NOT_REACHED` "call budget spent").
- F9 → the exit-3 test has a second mutation recorded `NOT_REACHED` "stopped after exit 3"; `test_a_failed_restore_exits_3`, and the restore failure path now records the remaining mutations the same way.
- F10 → `SKILL.md` step 3: exit 2 means reading the message (dirty tree or unusable command → `Unchecked:`, a fixable list or `--out` → fixed once), exit 128+n resumes with the same `--out`, every `NOT_REACHED` left at the end goes under `Unchecked:`; `test_every_refusal_and_interruption_is_handled`. README and CHANGELOG 0.11.0 describe the new refusals and the bytecode handling.

Verification: `bash scripts/check.sh` — ALL GREEN (2737 passed).

CI on PR #45 (owner decision of 2026-12-14): `Security / python-audit` was red over
CVE-2026-114134 in `black==26.5.1`, which predates this spec. `origin/main` (PR #44,
`black==26.10.1`) was merged into the branch; `bash scripts/check.sh` — ALL GREEN (2737 passed).
