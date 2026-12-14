import ast
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parents[1] / "bin"
SCRIPT = BIN / "review_mutate.py"
sys.path.insert(0, str(BIN))

RUNNER = """\
import os
import re
import signal
import subprocess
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
    open(os.environ.get("PID_FILE", os.devnull), "w").write(str(os.getpid()))
    time.sleep(30)
if value == 6:
    print("one")
    print("two")
    print("three")
    print("four")
    sys.exit(1)
if value == 7:
    child = subprocess.Popen([sys.executable, "-c", HOLDER])
    open(os.environ.get("PID_FILE", os.devnull), "w").write(str(child.pid))
    time.sleep(0.5)
    print("FAILED tests/test_rule.py::test_rule - background child left")
    sys.exit(1)
if value == 8:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(30)
sys.exit(0)
"""
HOLDER = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
RUNNER = RUNNER.replace("HOLDER])", repr(HOLDER) + "])")
HOOKS_DIR = "tools/hooks/git"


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
    (repo / HOOKS_DIR / "sub").mkdir(parents=True)
    (repo / "src" / "rule.py").write_bytes(rule)
    (repo / "runner.py").write_text(RUNNER)
    (repo / "other.txt").write_text("other\n")
    (repo / ".claude" / "x.py").write_text("VALUE = 0\n")
    (repo / HOOKS_DIR / "sub" / "pre-push").write_text("VALUE = 0\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_rule.py").write_text("pass\n")
    (repo / "-x.py").write_text("pass\n")
    (tmp_path / "outside.py").write_text("VALUE = 0\n")
    os.symlink("../outside.py", repo / "link.py")
    if review is None:
        review = {"testCommand": f"{sys.executable} runner.py"}
    config = {"review": review, "gitHooksDir": HOOKS_DIR}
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
    [
        ("untracked.py", "not tracked"),
        ("../outside.py", "outside the repository"),
        (".claude/x.py", ".claude/"),
        (f"{HOOKS_DIR}/sub/pre-push", "git hooks directory"),
        ("link.py", "outside the repository"),
    ],
)
def test_protected_paths_are_not_applied(repo, out, tmp_path, file):
    file, reason = file
    done = run_script(repo, [mutation(file=file)], out)
    assert done.returncode == 0, done.stderr
    assert results(out)["M1"]["status"] == "NOT_APPLIED"
    assert reason in results(out)["M1"]["detail"]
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
    done = run_script(repo, [mutation(new="VALUE = 4"), mutation("M2")], out)
    assert done.returncode == 3
    assert "other.txt" in done.stderr
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"
    found = results(out)
    assert found["M1"]["status"] == "GREEN"
    assert found["M2"]["status"] == "NOT_REACHED"
    assert found["M2"]["detail"] == "stopped after exit 3"


def test_a_failed_restore_exits_3(repo, monkeypatch, capsys):
    import review_mutate

    monkeypatch.chdir(repo)
    monkeypatch.setattr(review_mutate, "restore", lambda target, original, times: None)
    work = repo.parent / "work"
    work.mkdir()
    (work / "m.json").write_text(json.dumps([mutation(), mutation("M2", new="VALUE = 6")]))
    code = review_mutate.main([str(work / "m.json"), "--out", str(work / "r.json")])
    assert code == 3
    assert "src/rule.py could not be restored" in capsys.readouterr().err
    found = results(work / "r.json")
    assert [found[i]["detail"] for i in ("M1", "M2")] == ["stopped after exit 3"] * 2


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


@pytest.mark.parametrize(
    "tests, reason",
    [
        (["-x.py"], "looks like an option"),
        (["untracked.py"], "not tracked"),
        (["../outside.py"], "outside the repository"),
        (["tests/*.py"], "not tracked"),
        ([":(glob)tests/*.py"], "not tracked"),
    ],
)
def test_bad_test_arguments_are_not_applied(repo, out, tests, reason):
    run_script(repo, [mutation(tests=tests)], out)
    assert results(out)["M1"]["status"] == "NOT_APPLIED"
    assert reason in results(out)["M1"]["detail"]
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


@pytest.mark.parametrize("file", ["src", ".", "", "src/*.py", ":(glob)src/*.py"])
def test_a_directory_or_pattern_is_not_applied(repo, out, file):
    done = run_script(repo, [mutation(file=file), mutation("M2")], out)
    assert done.returncode == 0, done.stderr
    found = results(out)
    assert found["M1"]["status"] == "NOT_APPLIED"
    assert found["M2"]["status"] == "RED"
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""


PYTHON_SUITE = {
    "src/calc.py": "def positive(x):\n    return x > 0\n",
    "tests/__init__.py": "",
    "tests/test_calc.py": (
        "import unittest\n\nfrom src.calc import positive\n\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_positive(self):\n"
        "        self.assertTrue(positive(1))\n"
    ),
    "src/__init__.py": "",
}


def python_suite_repo(tmp_path: Path) -> Path:
    command = f"{sys.executable} -m unittest -q"
    repo = make_repo(tmp_path, review={"testCommand": command})
    for name, text in PYTHON_SUITE.items():
        (repo / name).write_text(text)
    (repo / ".gitignore").write_text("__pycache__/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "suite")
    return repo


def suite(repo: Path) -> subprocess.CompletedProcess:
    argv = [sys.executable, "-m", "unittest", "-q"]
    return subprocess.run(argv, cwd=repo, capture_output=True, text=True)


SAME_SIZE = [{"id": "M1", "file": "src/calc.py", "old": "x > 0", "new": "x < 0"}]


def test_a_same_size_mutation_leaves_no_stale_bytecode(tmp_path):
    repo = python_suite_repo(tmp_path)
    out = tmp_path / "work" / "results.json"
    done = run_script(repo, SAME_SIZE, out)
    assert done.returncode == 0, done.stderr
    assert results(out)["M1"]["status"] == "RED"
    assert not (repo / "src" / "__pycache__").exists()
    assert suite(repo).returncode == 0


def test_an_existing_bytecode_cache_is_not_taken_for_the_mutation(tmp_path):
    repo = python_suite_repo(tmp_path)
    assert suite(repo).returncode == 0
    out = tmp_path / "work" / "results.json"
    done = run_script(repo, SAME_SIZE, out)
    assert done.returncode == 0, done.stderr
    assert results(out)["M1"]["status"] == "RED"
    assert suite(repo).returncode == 0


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


def test_an_out_file_for_another_list_is_refused(repo, out):
    assert run_script(repo, [mutation("M1"), mutation("M2", new="VALUE = 6")], out).returncode == 0
    before = out.read_text()
    done = run_script(repo, [mutation("M1", new="VALUE = 2")], out)
    assert done.returncode == 2
    assert "another mutation list" in done.stderr and "`M1`" in done.stderr
    assert out.read_text() == before


def test_an_extended_list_resumes_with_the_same_out(repo, out):
    assert run_script(repo, [mutation("M1")], out).returncode == 0
    done = run_script(repo, [mutation("M1"), mutation("M2", new="VALUE = 6")], out)
    assert done.returncode == 0, done.stderr
    assert [r["status"] for r in results(out).values()] == ["RED", "RED"]


@pytest.mark.parametrize(
    "config, reason",
    [
        ({"review": {"testCommand": "no-such-program-xyz --flag"}}, "is not found"),
        ({"review": {"testCommand": "./missing.sh"}}, "is not found"),
        ({"review": {"testCommand": "python3 'unclosed"}}, "cannot be split"),
        ({"review": {"testCommand": "   "}}, "is empty"),
        ("{not json", "not valid JSON"),
    ],
)
def test_a_bad_configuration_is_refused_before_any_change(repo, out, config, reason):
    text = config if isinstance(config, str) else json.dumps(config)
    (repo / ".claude" / "workflow.json").write_text(text)
    git(repo, "commit", "-qam", "config")
    done = run_script(repo, [mutation()], out)
    assert done.returncode == 2, done.stderr
    assert reason in done.stderr
    assert "Traceback" not in done.stderr
    assert not out.exists()
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_an_out_file_in_a_missing_directory_is_refused(repo, tmp_path):
    (tmp_path / "work").mkdir()
    muts = tmp_path / "work" / "m.json"
    muts.write_text(json.dumps([mutation()]))
    out = tmp_path / "absent" / "r.json"
    argv = [sys.executable, str(SCRIPT), str(muts), "--out", str(out)]
    done = subprocess.run(argv, cwd=repo, capture_output=True, text=True)
    assert done.returncode == 2
    assert "does not exist" in done.stderr and "Traceback" not in done.stderr


def test_text_that_is_not_utf8_is_refused(repo, tmp_path):
    (tmp_path / "work").mkdir()
    muts = tmp_path / "work" / "m.json"
    muts.write_text('[{"id": "M1", "file": "src/rule.py", "old": "VALUE = 0", "new": "\\ud800"}]')
    out = tmp_path / "work" / "r.json"
    argv = [sys.executable, str(SCRIPT), str(muts), "--out", str(out)]
    done = subprocess.run(argv, cwd=repo, capture_output=True, text=True)
    assert done.returncode == 2
    assert "UTF-8" in done.stderr and "Traceback" not in done.stderr
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_a_program_that_cannot_start_is_an_error(repo, monkeypatch, capsys):
    import review_mutate

    real_popen = subprocess.Popen

    def refuse(argv, *args, **kwargs):
        if argv[0] == "git":
            return real_popen(argv, *args, **kwargs)
        raise PermissionError(13, "Permission denied")

    monkeypatch.chdir(repo)
    monkeypatch.setattr(review_mutate.subprocess, "Popen", refuse)
    work = repo.parent / "work"
    work.mkdir()
    (work / "m.json").write_text(json.dumps([mutation()]))
    code = review_mutate.main([str(work / "m.json"), "--out", str(work / "r.json")])
    assert code == 0
    found = results(work / "r.json")["M1"]
    assert found["status"] == "ERROR" and "could not be started" in found["detail"]
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"


def test_a_background_child_holding_the_output_does_not_hold_the_call(repo, out, tmp_path):
    pid_file = tmp_path / "child.pid"
    env = {**os.environ, "PID_FILE": str(pid_file)}
    started = time.monotonic()
    done = run_script(repo, [mutation(new="VALUE = 7")], out, env=env)
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started < 15
    found = results(out)["M1"]
    assert found["status"] == "RED" and "background child left" in found["detail"]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_a_run_ignoring_sigterm_is_killed_after_the_grace(repo, monkeypatch, capsys):
    import review_mutate

    monkeypatch.chdir(repo)
    monkeypatch.setattr(review_mutate, "RUN_SECONDS", 1)
    monkeypatch.setattr(review_mutate, "GRACE_SECONDS", 0.5)
    work = repo.parent / "work"
    work.mkdir()
    (work / "m.json").write_text(json.dumps([mutation(new="VALUE = 8")]))
    started = time.monotonic()
    code = review_mutate.main([str(work / "m.json"), "--out", str(work / "r.json")])
    assert code == 0
    assert time.monotonic() - started < 10
    found = results(work / "r.json")["M1"]
    assert found["status"] == "ERROR" and "timed out" in found["detail"]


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


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_restores_the_file(repo, out, tmp_path, signum):
    work = tmp_path / "work"
    work.mkdir()
    (work / "m.json").write_text(json.dumps([mutation(new="VALUE = 5"), mutation("M2")]))
    pid_file = tmp_path / "runner.pid"
    env = {**os.environ, "PID_FILE": str(pid_file)}
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), str(work / "m.json"), "--out", str(out)],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    rule = repo / "src" / "rule.py"
    while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text()):
        time.sleep(0.05)
    assert pid_file.exists() and rule.read_text() != "VALUE = 0\n"
    runner_pid = int(pid_file.read_text())
    proc.send_signal(signum)
    proc.communicate(timeout=20)
    assert proc.returncode == 128 + signum
    assert rule.read_text() == "VALUE = 0\n"
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""
    with pytest.raises(ProcessLookupError):
        os.kill(runner_pid, 0)
    found = results(out)
    assert found["M1"]["status"] == "NOT_REACHED" and "interrupted" in found["M1"]["detail"]
    assert found["M2"]["status"] == "NOT_REACHED"


class FakeClock:
    def __init__(self, step: float):
        self.t = 0.0
        self.step = step
        self.timeouts: list[float] = []

    def now(self) -> float:
        return self.t

    def run(self, argv, cwd, timeout):
        self.timeouts.append(timeout)
        self.t += self.step
        return 1, "FAILED x - assert"


@pytest.fixture
def budget(repo, monkeypatch, tmp_path):
    import review_mutate

    monkeypatch.chdir(repo)
    work = tmp_path / "work"
    work.mkdir()

    def call(muts, clock, constants=None):
        monkeypatch.setattr(review_mutate, "now", clock.now)
        monkeypatch.setattr(review_mutate, "run_tests", clock.run)
        for key, value in (constants or {}).items():
            monkeypatch.setattr(review_mutate, key, value)
        (work / "m.json").write_text(json.dumps(muts))
        code = review_mutate.main([str(work / "m.json"), "--out", str(work / "r.json")])
        return code, work / "r.json"

    return call


def test_the_call_budget_leaves_the_rest_not_reached(budget, capsys):
    clock = FakeClock(200)
    muts = [mutation(f"M{i}") for i in range(1, 6)]
    code, out = budget(muts, clock, {"CALL_SECONDS": 480, "HARD_SECONDS": 540})
    assert code == 0
    found = results(out)
    assert [found[f"M{i}"]["status"] for i in range(1, 6)] == ["RED"] * 3 + ["NOT_REACHED"] * 2
    assert "run again with the same --out" in capsys.readouterr().out
    assert json.loads(out.read_text())["elapsed_seconds"] == 600
    assert clock.timeouts == [300, 300, 140]


def test_no_run_starts_after_the_call_budget(budget, capsys):
    clock = FakeClock(250)
    muts = [mutation(f"M{i}") for i in range(1, 4)]
    code, out = budget(muts, clock, {"CALL_SECONDS": 480, "HARD_SECONDS": 540})
    assert code == 0
    found = results(out)
    assert [found[f"M{i}"]["status"] for i in range(1, 4)] == ["RED", "RED", "NOT_REACHED"]
    assert found["M3"]["detail"] == "call budget spent"
    assert clock.timeouts == [300, 290]


def test_a_second_call_skips_recorded_ids(budget, capsys):
    muts = [mutation(f"M{i}") for i in range(1, 6)]
    code, out = budget(muts, FakeClock(200), {"CALL_SECONDS": 480, "HARD_SECONDS": 540})
    second = FakeClock(10)
    code, out = budget(muts, second, {"CALL_SECONDS": 480, "HARD_SECONDS": 540})
    assert code == 0
    assert len(second.timeouts) == 2
    assert all(r["status"] == "RED" for r in results(out).values())
    assert json.loads(out.read_text())["elapsed_seconds"] == 620
    assert "done" in capsys.readouterr().out


def test_the_total_budget_stops_new_runs(budget, capsys):
    muts = [mutation(f"M{i}") for i in range(1, 4)]
    consts = {"TOTAL_SECONDS": 500, "CALL_SECONDS": 480, "HARD_SECONDS": 540}
    code, out = budget(muts, FakeClock(250), consts)
    assert [r["status"] for r in json.loads(out.read_text())["results"]] == [
        "RED",
        "RED",
        "NOT_REACHED",
    ]
    assert "total budget spent" in capsys.readouterr().out
    again = FakeClock(1)
    budget(muts, again, consts)
    assert again.timeouts == []
    assert "total budget spent" in capsys.readouterr().out


def test_a_run_never_outlives_the_remaining_budget(budget):
    clock = FakeClock(0)
    out_file = None
    code, out_file = budget([mutation()], clock, {"TOTAL_SECONDS": 1800})
    assert clock.timeouts == [300]
    clock = FakeClock(0)
    out_file.write_text(json.dumps({"elapsed_seconds": 1700, "results": []}))
    budget([mutation()], clock, {"TOTAL_SECONDS": 1800})
    assert clock.timeouts == [100]
    assert results(out_file)["M1"]["status"] == "RED"


def test_a_run_cut_by_the_budget_is_not_reached(budget, monkeypatch):
    import review_mutate

    class Cut(FakeClock):
        def run(self, argv, cwd, timeout):
            self.timeouts.append(timeout)
            return None, ""

    code, out = budget([mutation()], Cut(0), {"TOTAL_SECONDS": 100})
    assert results(out)["M1"]["status"] == "NOT_REACHED"
    assert review_mutate.RUN_SECONDS == 300


def test_more_than_40_mutations_are_refused(repo, out):
    muts = [mutation(f"M{i}") for i in range(41)]
    done = run_script(repo, muts, out)
    assert done.returncode == 2
    assert "40" in done.stderr
    assert not out.exists()
    assert (repo / "src" / "rule.py").read_text() == "VALUE = 0\n"
