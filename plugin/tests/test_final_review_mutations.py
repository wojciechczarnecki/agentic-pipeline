from pathlib import Path

from test_review_depth import collapse, report_step, section

PLUGIN = Path(__file__).resolve().parents[1]


# SPEC 016: the tests perspective returns mutations, the reviewer runs them with a script after
# all three perspectives have returned, and every report says what it did not check. Texts are
# compared whitespace-collapsed, because the skills are hard-wrapped.
def brief_of_tests() -> str:
    return report_step(2).split("**Tests:**", 1)[1].split("The finding format", 1)[0]


def test_the_skill_starts_the_dedicated_agents():
    step = report_step(2)
    for name in ["review-compliance", "review-quality", "review-tests"]:
        assert f"`pipeline:{name}`" in step, name
    assert "`models.final-review`" in step


def test_the_brief_of_tests_returns_a_json_list():
    brief = brief_of_tests()
    assert "JSON list" in brief and "riskiest" in brief
    assert "never edit a file" in brief
    assert "Break the code" not in brief and "restore the file" not in brief


def test_the_script_runs_after_all_three():
    step = report_step(3)
    assert "`review_mutate.py <list> --out <results>`" in step
    assert "after all three perspectives have returned" in step
    assert "before you write anything" in step


def test_red_detail_is_read_and_green_is_a_finding():
    step = report_step(3)
    assert "`detail` of every `RED`" in step
    for kind in ["import", "collection", "syntax", "lint"]:
        assert kind in step.split("`detail` of every `RED`", 1)[1].split(";", 1)[0], kind
    assert "Every `GREEN` is a finding" in step


def test_error_and_not_applied_are_fixed_once_or_unchecked():
    step = report_step(3)
    assert "`ERROR` or `NOT_APPLIED`" in step
    assert "corrected once" in step and "`Unchecked:`" in step
    assert "`NOT_REACHED`" in step and "`total budget spent`" in step


def test_a_missing_test_command_goes_to_unchecked():
    step = report_step(3)
    assert "Exit 4" in step and "`review.testCommand`" in step and "`.claude/workflow.json`" in step
    assert "Exit 2" in step and "Exit 3" in step and "git restore -- <file>" in step
    assert "`Bash(review_mutate.py *)`" in step


def test_every_refusal_and_interruption_is_handled():
    step = report_step(3)
    exit_2 = step.split("Exit 2", 1)[1].split("Exit 3", 1)[0]
    assert "read the message" in exit_2 and "fix once" in exit_2
    assert "Exit 128+n" in step
    assert "exit 3 or an interruption" in step
    assert "new `--out` path for every review" in step


def test_the_script_call_uses_the_longest_bash_timeout():
    step = report_step(3)
    assert "foreground Bash call" in step and "`timeout`" in step and "600000 ms" in step
    assert "`run again with the same --out`" in step


def test_corrections_count_toward_the_cap():
    step = report_step(3)
    assert "first 40 entries" in step
    assert "corrections included" in step and "past 40" in step


def test_the_report_always_has_an_unchecked_line():
    step = report_step(4)
    assert "`Unchecked: <items> | none`" in step
    assert "never in the `- **F<n>**` form" in step
    assert "the matrix, the `Unchecked:` line and one line" in step


def test_summary_repeats_unchecked():
    assert "SUMMARY" in report_step(4) and "repeat the `Unchecked:` line" in report_step(4)
    reviewer = collapse((PLUGIN / "agents" / "reviewer.md").read_text())
    metrics = reviewer.split("METRICS of this stage:", 1)[1].split("## Stage agent contract")[0]
    assert "`Unchecked:`" in metrics
    assert "`Unchecked:`" in collapse(section("ship", "Gate: final review"))


def test_without_agent_the_script_still_runs_last():
    step = report_step(2)
    sentence = step.split("Without the `Agent` tool", 1)[1].split("step 4", 1)[0]
    assert "one after another" in sentence and "list, not edits" in sentence
    assert "still runs" in sentence and "after all three" in sentence


def test_report_mode_mutates_only_through_the_script():
    guardrails = collapse(section("final-review", "Guardrails"))
    assert "no perspective edits a file" in guardrails
    assert "`review_mutate.py`" in guardrails
