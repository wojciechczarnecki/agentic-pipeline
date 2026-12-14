import json
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
CHANGELOG = (PLUGIN / "CHANGELOG.md").read_text()
README = (PLUGIN / "README.md").read_text()


# 0.11.0: final-review mutations by script. A later bump keeps this green; the section for the
# manifest version is pinned in test_readme.py.
def test_the_manifest_is_at_least_0_11_0():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert tuple(int(part) for part in manifest["version"].split(".")) >= (0, 11, 0)


def test_the_changelog_records_the_safe_mutations():
    assert "\n## 0.11.0\n" in CHANGELOG
    section = CHANGELOG.split("\n## 0.11.0\n", 1)[1].split("\n## ", 1)[0]
    tokens = [
        "`review_mutate.py`",
        "`review.testCommand`",
        "`review.redExitCodes`",
        "`Bash(review_mutate.py *)`",
        "`Unchecked:`",
        "`maxTurns`",
        "**consumer impact:**",
    ]
    for token in tokens:
        assert token in section, token


def test_the_readme_documents_the_mutation_script_and_the_agents():
    for token in [
        "`pipeline:review-compliance`",
        "`pipeline:review-quality`",
        "`pipeline:review-tests`",
        "`Bash(review_mutate.py *)`",
        "`review_mutate.py`",
        "`Unchecked:`",
        "`NOT_REACHED`",
    ]:
        assert token in README, token
