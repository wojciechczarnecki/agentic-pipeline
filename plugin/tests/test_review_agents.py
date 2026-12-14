import sys
from pathlib import Path

import pytest
from test_plugin_structure import frontmatter
from test_review_depth import PERSPECTIVE_FILTERS, collapse

PLUGIN = Path(__file__).resolve().parents[1]
NAMES = ["review-compliance", "review-quality", "review-tests"]
WRITING_TOOLS = {"Write", "Edit", "NotebookEdit", "Agent"}

sys.path.insert(0, str(Path(__file__).parent))


def agent(name: str) -> Path:
    return PLUGIN / "agents" / f"{name}.md"


@pytest.mark.parametrize("name", NAMES)
def test_perspective_frontmatter(name):
    fields = frontmatter(agent(name))
    assert fields["name"] == name
    assert fields["model"] == "inherit"
    assert fields["maxTurns"] == "80"
    assert "skills" not in fields
    assert "effort" not in fields


@pytest.mark.parametrize("name", NAMES)
def test_no_perspective_has_a_writing_tool(name):
    tools = {tool.strip() for tool in frontmatter(agent(name))["tools"].split(",")}
    assert {"Read", "Grep", "Glob", "Bash"} <= tools
    assert not tools & WRITING_TOOLS


def test_only_the_quality_perspective_runs_a_skill():
    for name in NAMES:
        tools = frontmatter(agent(name))["tools"]
        assert ("Skill" in tools) == (name == "review-quality")


@pytest.mark.parametrize("name", NAMES)
def test_incomplete_and_unchecked_in_every_agent(name):
    text = collapse(agent(name).read_text())
    assert "`INCOMPLETE`" in text
    assert "`Unchecked: <items> | none`" in text
    assert "never an empty reply" in text
    assert "one of three independent perspectives" in text


@pytest.mark.parametrize("name", NAMES)
def test_no_perspective_edits_a_file(name):
    text = collapse(agent(name).read_text())
    assert "never change a file" in text
    for token in ["sed -i", "git checkout", "git restore", "git stash"]:
        assert token in text, token


def test_the_tests_agent_names_the_mutation_shape():
    text = collapse(agent("review-tests").read_text())
    for key in ["id", "file", "old", "new", "tests"]:
        assert f'"{key}"' in text, key
    assert "`M1`" in text and "never `F<n>`" in text


@pytest.mark.parametrize("name", NAMES)
def test_no_cap_or_severity_filter_in_a_perspective(name):
    text = collapse(agent(name).read_text())
    found = [pattern.pattern for pattern in PERSPECTIVE_FILTERS if pattern.search(text)]
    assert not found, found
