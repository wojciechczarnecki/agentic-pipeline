import re
from pathlib import Path

import pytest
from test_templates_language import section_map

PLUGIN = Path(__file__).resolve().parents[1]
STAGE_SKILLS = ["idea", "plan", "plan-review", "implement", "final-review", "ship"]
AGENTS = ["planner", "plan-reviewer", "implementer", "reviewer"]
PERSPECTIVE_AGENTS = ["review-compliance", "review-quality", "review-tests"]
# `init` is the scaffold, not a pipeline stage: it asks for `language` instead of obeying it.
NOT_STAGES = {"init"}


def skill_text(name: str) -> str:
    return (PLUGIN / "skills" / name / "SKILL.md").read_text()


def agent_text(name: str) -> str:
    return (PLUGIN / "agents" / f"{name}.md").read_text()


def section(text: str, heading: str) -> str:
    assert f"\n{heading}\n" in text, heading
    return text.split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0].strip()


def bullets(block: str) -> list[str]:
    items: list[str] = []
    for line in block.splitlines():
        if line.startswith("- "):
            items.append(line)
        elif items and line.startswith("  "):
            items[-1] += " " + line.strip()
    return items


# The language contract (plugin/README.md, SPEC 006 AC1–AC2) reaches every stage as one
# block, so a stage cannot drift from the others: files in `language`, commits and PR titles
# in English, the conversation in the session language.
def test_the_language_block_is_identical_everywhere():
    blocks = {name: section(skill_text(name), "## Language") for name in STAGE_SKILLS}
    assert len(set(blocks.values())) == 1, sorted(blocks)
    items = bullets(next(iter(blocks.values())))
    assert len(items) == 3
    assert "`language`" in items[0]
    for token in ["commit", "PR", "English"]:
        assert token in items[1], token
    assert "session" in items[2]


# The lists above are the parametrisation of every check here; a new stage skill or agent
# that is not on them would slip past the language contract, so they have to be complete.
def test_the_lists_cover_every_stage_and_agent():
    skills = {path.parent.name for path in (PLUGIN / "skills").glob("*/SKILL.md")}
    assert skills - NOT_STAGES == set(STAGE_SKILLS)
    found = {path.stem for path in (PLUGIN / "agents").glob("*.md")}
    assert found == set(AGENTS) | set(PERSPECTIVE_AGENTS)


@pytest.mark.parametrize("agent", AGENTS)
def test_every_agent_states_its_language_part(agent):
    contract = section(agent_text(agent), "## Stage agent contract")
    assert "`language`" in contract
    assert "English" in contract


TEMPLATE_READS = {"idea": "SPEC", "plan": "PLAN"}
MAP_PATH = "${CLAUDE_PLUGIN_ROOT}/templates/sections.md"


def template_headings(document: str) -> set[str]:
    headings = set()
    for language in ("pl", "en"):
        text = (PLUGIN / "templates" / f"{document}.{language}.md").read_text()
        headings |= {line for line in text.splitlines() if re.match(r"#+ ", line)}
    return headings


# `idea` and `plan` read the one template for the current `language` at run time (SPEC 007,
# AC3) instead of carrying both inline; the files under `templates/` are the only copy.
@pytest.mark.parametrize("skill", sorted(TEMPLATE_READS))
def test_idea_and_plan_read_their_template(skill):
    document = TEMPLATE_READS[skill]
    text = skill_text(skill)
    choice = section(text, f"## {document}.md template")
    root = "${CLAUDE_PLUGIN_ROOT}/templates"
    assert f"{root}/{document}.pl.md" in choice
    assert "`Read`" in choice
    assert "`language`" in choice
    english = [line for line in choice.splitlines() if f"{root}/{document}.en.md" in line]
    assert len(english) == 1
    for phrase in ["a missing key", "any other value"]:
        assert phrase in english[0], phrase
    assert "```markdown" not in text and "````markdown" not in text
    own = {line for line in text.splitlines() if line.startswith("## ")}
    lines = set(text.splitlines())
    leaked = sorted((template_headings(document) - own) & lines)
    assert not leaked, leaked


def mapping_block(name: str) -> str:
    return section(skill_text(name), "## Section map")


# Every stage reads the section map from the plugin at run time (SPEC 007, AC4), through one
# block shared by all six skills.
def test_every_stage_reads_the_section_map():
    blocks = {name: mapping_block(name) for name in STAGE_SKILLS}
    assert len(set(blocks.values())) == 1, sorted(blocks)
    block = blocks[STAGE_SKILLS[0]]
    assert MAP_PATH in block
    assert "`Read`" in block
    assert "either" in block
    assert "Before you look for a section" in block
    for name in STAGE_SKILLS:
        assert "section map in the README" not in skill_text(name), name


# A failed read ends the stage with the file and the rule to add (SPEC 007, AC5): a stage that
# guessed the headings would miss the Polish owner-decisions heading and escalate on an
# accepted dependency.
def test_a_failed_read_stops_the_stage():
    block = mapping_block(STAGE_SKILLS[0])
    for token in [
        "RESULT: ESCALATE",
        "STOP",
        "Read(~/.claude/plugins/cache/<marketplace>/pipeline/**)",
        "Read(//",
        "permissions.allow",
    ]:
        assert token in block, token
    for skill, document in TEMPLATE_READS.items():
        choice = normalise(section(skill_text(skill), f"## {document}.md template"))
        assert '"Section map"' in choice, skill


def test_plan_writes_in_the_current_language():
    step = section(skill_text("plan"), "## Steps").split("\n5. ", 1)[1].split("\n6. ", 1)[0]
    assert "`language`" in step
    assert "SPEC" in step
    assert "do not translate" in step


def numbered_step(block: str, number: int) -> str:
    assert f"\n{number}. " in f"\n{block}", number
    return f"\n{block}".split(f"\n{number}. ", 1)[1].split(f"\n{number + 1}. ", 1)[0]


def test_plan_review_checks_the_language():
    step = numbered_step(section(skill_text("plan-review"), "## Steps"), 3)
    assert any("`language`" in item for item in bullets(step.replace("\n   ", "\n")))


def test_final_review_titles_the_pr_in_english():
    step = numbered_step(section(skill_text("final-review"), "## Apply mode"), 3)
    pr = [item for item in bullets(step.replace("\n   ", "\n")) if "gh pr create" in item]
    assert len(pr) == 1
    for token in ["--title", "English", "`language`"]:
        assert token in pr[0], token


def test_ship_talks_to_the_owner_in_the_session_language():
    text = skill_text("ship")
    for heading in ["## Gate: final review", "## Result protocol"]:
        assert "session" in section(text, heading), heading


def test_severities_are_tokens():
    assert "`[blocker|worth-fixing|nit] " in skill_text("final-review")
    plan_review = skill_text("plan-review")
    for token in ["`blocker`", "`major`", "`minor`"]:
        assert token in plan_review, token
    assert "`worth-fixing`" in section(skill_text("ship"), "## Gate: final review")
    texts = [skill_text(name) for name in STAGE_SKILLS] + [agent_text(name) for name in AGENTS]
    for text in texts:
        assert "worth fixing" not in text


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def heading_text(literal: str) -> str:
    text = literal.lstrip("#").strip().replace("**", "")
    return text[:-1] if text.endswith(":") else text


def without_fences(text: str) -> str:
    kept, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    return "\n".join(kept)


def quoted(text: str) -> list[str]:
    return re.findall(r"`([^`]+)`", normalise(without_fences(text)))


FILES = [f"skills/{name}/SKILL.md" for name in STAGE_SKILLS + sorted(NOT_STAGES)] + [
    f"agents/{name}.md" for name in AGENTS
]
# Heading-like spans that are not SPEC/PLAN sections: frontmatter keys, the init scaffold's
# placeholder marker, the RESULT key an escalation carries (SPEC 014) and the two layer
# markers `init` strips from the CI templates (SPEC 015) and the `Unchecked:` line of the
# final-review report (SPEC 016).
OTHER_HEADINGS: set[str] = {
    "metrics:",
    "status:",
    "TODO:",
    "KIND:",
    "Unchecked:",
    "# root layer",
    "# subdirectory layer",
}


# A stage names a section by its English heading only (SPEC 008): the Polish twin comes from
# templates/sections.md, which every stage reads before it looks for a section. A Polish
# heading without a Polish letter (`Cel`, `Kroki`) would slip past the letter check, so the
# heading text is matched as a whole word, with case.
@pytest.mark.parametrize("path", FILES)
def test_no_polish_heading_is_named(path):
    flat = normalise((PLUGIN / path).read_text())
    named = []
    for _, _, polish, english in section_map():
        if polish == english:
            continue
        name = heading_text(polish)
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", flat):
            named.append(polish)
    assert not named, (path, named)


def heading_like(span: str) -> bool:
    return (
        span.startswith(("#", "**"))
        or span.endswith(":")
        or (span.startswith("(") and span.endswith(")"))
    )


# Every quoted heading or map literal (`## …`, `**…:**`, `…:`, `(…)`) is the English literal
# of a map row, so a stage cannot name a section the templates do not have. A literal that
# ends in "— " is a prefix (`## Topic — <name>`) and matches a span that starts
# with it.
def is_english_literal(span: str, english: set[str]) -> bool:
    return span in english or any(
        literal.endswith("— ") and span.startswith(literal) for literal in english
    )


@pytest.mark.parametrize("path", FILES)
def test_quoted_headings_are_english_map_literals(path):
    english = {row[3] for row in section_map()} | OTHER_HEADINGS
    spans = quoted((PLUGIN / path).read_text())
    unknown = [
        span for span in spans if heading_like(span) and not is_english_literal(span, english)
    ]
    assert not unknown, (path, unknown)


def test_a_prefix_literal_admits_only_its_own_headings():
    english = {"## Topic — ", "## Steps"}
    assert is_english_literal("## Topic — <name>", english)
    assert is_english_literal("## Steps", english)
    assert not is_english_literal("## Temat — <nazwa>", english)
    assert not is_english_literal("## Steps and more", english)


def test_the_heading_checks_see_wrapped_spans():
    text = "you read `## Owner\nsummary` from the plan"
    assert "## Owner summary" in quoted(text)
    assert heading_text("Automatic verification:") == "Automatic verification"
    assert heading_text("**Approach:**") == "Approach"
    assert heading_text("## Read context") == "Read context"
    for span in ["## Goal", "**Approach:**", "Automatic verification:", "(assumption)"]:
        assert heading_like(span), span
    assert not heading_like("git diff origin/main...HEAD")
