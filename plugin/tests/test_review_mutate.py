import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parents[1] / "bin"
SCRIPT = BIN / "review_mutate.py"
sys.path.insert(0, str(BIN))

RUNNER = """\
import re
import sys
import time

text = open("src/rule.py").read()
value = int(re.search(r"VALUE = (\\d+)", text).group(1))
if value == 1:
    print("some noise")
    print("FAILED tests/test_rule.py::test_rule - args=" + repr(sys.argv[1:]))
    sys.exit(1)
if value == 2:
    sys.exit(2)
if value == 3:
    print("ERROR: test_rule (unittest.loader._FailedTest.test_rule)")
    print("ImportError: cannot import name 'x'")
    sys.exit(1)
if value == 4:
    open("other.txt", "a").write("left behind\\n")
if value == 5:
    time.sleep(30)
if value == 6:
    print("one")
    print("two")
    print("three")
    print("four")
    sys.exit(1)
sys.exit(0)
"""


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout


def make_repo(tmp_path: Path, rule: bytes = b"VALUE = 0\n", review: dict | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / ".claude").mkdir()
    (repo / "scripts" / "git-hooks").mkdir(parents=True)
    (repo / "src" / "rule.py").write_bytes(rule)
    (repo / "runner.py").write_text(RUNNER)
    (repo / "other.txt").write_text("other\n")
    (repo / ".claude" / "x.py").write_text("VALUE = 0\n")
    (repo / "scripts" / "git-hooks" / "pre-push").write_text("VALUE = 0\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_rule.py").write_text("pass\n")
    (tmp_path / "outside.py").write_text("VALUE = 0\n")
    os.symlink("../outside.py", repo / "link.py")
    if review is None:
        review = {"testCommand": f"{sys.executable} runner.py"}
    config = {"review": review, "gitHooksDir": "scripts/git-hooks"}
    (repo / ".claude" / "workflow.json").write_text(json.dumps(config))
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.test")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    (repo / "untracked.py").write_text("VALUE = 0\n")
    return repo


def mutation(id_: str = "M1", file: str = "src/rule.py", new: str = "VALUE = 1", **extra) -> dict:
    return {"id": id_, "file": file, "old": "VALUE = 0", "new": new, **extra}


def run_script(repo: Path, muts: list, out: Path, env=None) -> subprocess.CompletedProcess:
    work = out.parent
    work.mkdir(exist_ok=True)
    muts_file = work / "mutations.json"
    muts_file.write_text(json.dumps(muts))
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(muts_file), "--out", str(out)],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )


def results(out: Path) -> dict:
    return {r["id"]: r for r in json.loads(out.read_text())["results"]}


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "work" / "results.json"


def test_a_dirty_tree_is_refused(repo, out):
    (repo / "other.txt").write_text("edited\n")
    done = run_script(repo, [mutation()], out)
    assert done.returncode == 2
    assert "clean" in done.stderr + done.stdout
    assert not out.exists()
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_old_text_must_occur_exactly_once(repo, out):
    (repo / "src" / "rule.py").write_text("VALUE = 0\nVALUE = 0\n")
    git(repo, "commit", "-qam", "twice")
    muts = [mutation("M1"), {"id": "M2", "file": "src/rule.py", "old": "NOPE", "new": "x"}]
    done = run_script(repo, muts, out)
    assert done.returncode == 0, done.stderr
    found = results(out)
    assert found["M1"]["status"] == "NOT_APPLIED" and "2" in found["M1"]["detail"]
    assert found["M2"]["status"] == "NOT_APPLIED" and "0" in found["M2"]["detail"]
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\nVALUE = 0\n"
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""


@pytest.mark.parametrize(
    "file",
    ["untracked.py", "../outside.py", ".claude/x.py", "scripts/git-hooks/pre-push", "link.py"],
)
def test_protected_paths_are_not_applied(repo, out, tmp_path, file):
    done = run_script(repo, [mutation(file=file)], out)
    assert done.returncode == 0, done.stderr
    assert results(out)["M1"]["status"] == "NOT_APPLIED"
    assert (tmp_path / "outside.py").read_text() == "VALUE = 0\n"
    assert (repo / "untracked.py").read_text() == "VALUE = 0\n"
    assert (repo / ".claude" / "x.py").read_text() == "VALUE = 0\n"
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""


def test_each_file_is_restored_byte_for_byte(tmp_path):
    original = "VALUE = 0\r\n# café\r\n".encode()
    repo = make_repo(tmp_path, rule=original)
    out = tmp_path / "work" / "results.json"
    done = run_script(repo, [mutation("M1"), mutation("M2", new="VALUE = 6")], out)
    assert done.returncode == 0, done.stderr
    assert (repo / "src" / "rule.py").read_bytes() == original
    assert [r["status"] for r in json.loads(out.read_text())["results"]] == ["RED", "RED"]


def test_a_change_left_in_the_tree_exits_3(repo, out):
    done = run_script(repo, [mutation(new="VALUE = 4")], out)
    assert done.returncode == 3
    assert "other.txt" in done.stderr
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_exit_codes_map_to_results(repo, out):
    muts = [
        mutation("M1", new="VALUE = 0"),
        mutation("M2", new="VALUE = 1"),
        mutation("M3", new="VALUE = 2"),
    ]
    done = run_script(repo, muts, out)
    assert done.returncode == 0, done.stderr
    found = results(out)
    assert [found[i]["status"] for i in ("M1", "M2", "M3")] == ["GREEN", "RED", "ERROR"]
    assert [found[i]["exit_code"] for i in ("M1", "M2", "M3")] == [0, 1, 2]
    assert isinstance(found["M2"]["seconds"], float)
    assert found["M1"]["file"] == "src/rule.py"


def test_red_exit_codes_come_from_the_config(tmp_path):
    review = {"testCommand": f"{sys.executable} runner.py", "redExitCodes": [1, 2]}
    repo = make_repo(tmp_path, review=review)
    out = tmp_path / "work" / "results.json"
    run_script(repo, [mutation("M1", new="VALUE = 2")], out)
    assert results(out)["M1"]["status"] == "RED"


def test_the_command_runs_without_a_shell(tmp_path):
    review = {"testCommand": f"{sys.executable} runner.py ';' '$HOME' 'a b'"}
    repo = make_repo(tmp_path, review=review)
    out = tmp_path / "work" / "results.json"
    run_script(repo, [mutation()], out)
    assert "[';', '$HOME', 'a b']" in results(out)["M1"]["detail"]


def test_test_files_are_appended(repo, out):
    muts = [mutation(tests=["tests/test_rule.py", "tests/test_rule.py::test_x"])]
    run_script(repo, muts, out)
    detail = results(out)["M1"]["detail"]
    assert "['tests/test_rule.py', 'tests/test_rule.py::test_x']" in detail


@pytest.mark.parametrize("tests", [["-k"], ["untracked.py"], ["../outside.py"]])
def test_bad_test_arguments_are_not_applied(repo, out, tests):
    run_script(repo, [mutation(tests=tests)], out)
    assert results(out)["M1"]["status"] == "NOT_APPLIED"
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_detail_is_the_first_failure_line_or_the_tail(repo, out):
    muts = [mutation("M1", new="VALUE = 1"), mutation("M2", new="VALUE = 6")]
    run_script(repo, muts, out)
    found = results(out)
    assert found["M1"]["detail"].startswith("FAILED tests/test_rule.py::test_rule")
    assert found["M2"]["detail"] == "two | three | four"


def test_a_unittest_import_error_shows_in_the_detail(repo, out):
    run_script(repo, [mutation(new="VALUE = 3")], out)
    found = results(out)["M1"]
    assert found["status"] == "RED"
    assert "ImportError" in found["detail"]


def test_a_run_over_its_timeout_is_an_error(repo, monkeypatch, capsys):
    import review_mutate

    monkeypatch.chdir(repo)
    monkeypatch.setattr(review_mutate, "RUN_SECONDS", 1)
    work = repo.parent / "work"
    work.mkdir()
    (work / "m.json").write_text(json.dumps([mutation(new="VALUE = 5")]))
    code = review_mutate.main([str(work / "m.json"), "--out", str(work / "r.json")])
    assert code == 0
    found = results(work / "r.json")["M1"]
    assert found["status"] == "ERROR" and "timed out" in found["detail"]
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_without_a_test_command_nothing_changes(tmp_path):
    repo = make_repo(tmp_path, review={"redExitCodes": [1]})
    out = tmp_path / "work" / "results.json"
    done = run_script(repo, [mutation()], out)
    assert done.returncode == 4
    assert "review.testCommand" in done.stderr + done.stdout
    assert not out.exists()
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""


def test_an_out_file_inside_the_repository_is_refused(repo):
    done = run_script(repo, [mutation()], repo / "docs-results.json")
    assert done.returncode == 2
    assert not (repo / "docs-results.json").exists()


@pytest.mark.parametrize(
    "muts",
    [
        {"id": "M1"},
        [{"id": "M1", "file": "src/rule.py", "old": "", "new": "x"}],
        [mutation("M1"), mutation("M1")],
        [{"id": "", "file": "src/rule.py", "old": "a", "new": "b"}],
    ],
)
def test_a_malformed_list_is_refused(repo, out, muts):
    done = run_script(repo, muts, out)
    assert done.returncode == 2
    assert not out.exists()


def test_the_script_imports_the_standard_library_only():
    tree = ast.parse(SCRIPT.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert names - set(sys.stdlib_module_names) <= {"workflow_config"}
    assert os.access(SCRIPT, os.X_OK)
    assert SCRIPT.read_text().startswith("#!/usr/bin/env python3\n")


def test_the_script_runs_from_path(repo, out):
    env = {**os.environ, "PATH": f"{BIN}{os.pathsep}{os.environ['PATH']}"}
    muts_file = out.parent
    muts_file.mkdir()
    (muts_file / "m.json").write_text(json.dumps([mutation()]))
    done = subprocess.run(
        ["review_mutate.py", str(muts_file / "m.json"), "--out", str(out)],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    assert results(out)["M1"]["status"] == "RED"
