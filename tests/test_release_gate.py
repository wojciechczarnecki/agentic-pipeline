"""The repository's own pre-push hook: main is protected, and a minor or major release
tag needs a green eval receipt for the very commit being tagged.

These are repository rules, not plugin behaviour — the plugin stays project-independent,
so they cannot live in plugin/tests.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "git-hooks" / "pre-push"
RECEIPT = ROOT / "plugin" / "evals" / "last-run.json"
EVAL_RECEIPT = ROOT / "scripts" / "eval_receipt.py"
RESULT = ROOT / "tests" / "fixtures" / "eval-result.json"
SHA = "0" * 40

_spec = importlib.util.spec_from_file_location("eval_receipt", EVAL_RECEIPT)
eval_receipt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eval_receipt)


def push(ref: str, local_ref: str = "refs/heads/local") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(HOOK), "origin", "git@github.com:o/r.git"],
        input=f"{local_ref} {SHA} {ref} {SHA}\n",
        text=True,
        capture_output=True,
        cwd=ROOT,
    )


def commit_with(tmp_path: Path, files: dict[str, str | None], parent: str = "HEAD") -> str:
    """A throwaway commit on `parent` with `files` ({path: text}; None removes the path) —
    no ref and no checkout, so the working tree and the real branch stay as they are."""

    def run_git(*args: str, **kwargs) -> str:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True, **kwargs
        ).stdout.strip()

    # CI has no git identity, and commit-tree needs one.
    env = {
        **os.environ,
        "GIT_INDEX_FILE": str(tmp_path / "index"),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    run_git("read-tree", parent, env=env)
    for path, text in files.items():
        if text is None:
            run_git("update-index", "--force-remove", path, env=env)
        else:
            blob = run_git("hash-object", "-w", "--stdin", input=text)
            run_git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
    tree = run_git("write-tree", env=env)
    return run_git("commit-tree", tree, "-p", parent, "-m", "release gate test", env=env)


RECEIPT_PATH = RECEIPT.relative_to(ROOT).as_posix()


@pytest.fixture
def receipt(tmp_path):
    """Commit a receipt on a throwaway commit and return it: the hook reads the receipt from
    the tagged commit, never from the working tree. `working` also swaps a receipt into the
    working tree, and whatever was there is restored, so a real one is never lost."""
    previous = RECEIPT.read_text() if RECEIPT.exists() else None

    names = [path.parent.name for path in (ROOT / "plugin" / "evals").glob("*/case.yaml")]
    total = len(names)

    def write(
        fingerprint: str,
        green: bool,
        cases_total: int = None,
        model="default",
        runs: int = 3,
        parent: str = "HEAD",
        edit=None,
        working: str | None = None,
    ) -> str:
        written = {
            "plugin_fingerprint": fingerprint,
            "green": green,
            "cases_total": total if cases_total is None else cases_total,
            "cases": {
                name: {"runs": runs, "passed": runs, "errors": 0, "verdict": "pass"}
                for name in names
            },
        }
        if model is not None:
            written["model"] = model
        if edit:
            edit(written)
        if working is not None:
            RECEIPT.write_text(working)
        return commit_with(tmp_path, {RECEIPT_PATH: json.dumps(written) + "\n"}, parent)

    yield write

    if previous is None:
        RECEIPT.unlink(missing_ok=True)
    else:
        RECEIPT.write_text(previous)


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/master"])
def test_push_to_protected_branch_is_rejected(ref):
    assert push(ref).returncode == 1


def test_push_to_feature_branch_passes():
    assert push("refs/heads/feat/001-x").returncode == 0


# A patch is usually a hook or a documentation fix, and a full suite costs real money.
def test_a_patch_tag_needs_no_eval():
    assert push("refs/tags/pipeline--v0.3.1").returncode == 0


@pytest.mark.parametrize("tag", ["pipeline--v0.3.0", "pipeline--v1.0.0"])
def test_a_minor_or_major_tag_without_a_receipt_is_rejected(tag, tmp_path):
    tagged = commit_with(tmp_path, {RECEIPT_PATH: None})
    result = push(f"refs/tags/{tag}", local_ref=tagged)
    assert result.returncode == 1
    assert "tagged\npre-push: commit has no eval receipt" in result.stderr
    assert "scripts/eval.sh" in result.stderr


def fingerprint(ref: str = "HEAD", repo: Path = ROOT) -> str:
    """What plugin/ contains at `ref` — the receipt's own measure, recomputed."""
    listing = subprocess.run(
        ["git", "ls-tree", "-r", ref, "--", "plugin/"],
        cwd=repo,
        capture_output=True,
        text=True,
    ).stdout
    kept = "".join(
        line + "\n" for line in listing.splitlines() if "evals/last-run.json" not in line
    )
    return hashlib.sha256(kept.encode()).hexdigest()


# A sha would not survive the squash merge that lands the release, so the receipt
# fingerprints plugin/'s contents and the hook recomputes them at tag time.
def test_a_receipt_from_a_different_plugin_state_is_rejected(receipt):
    tagged = receipt("0" * 64, green=True)
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "plugin/ changed since the eval ran" in result.stderr


def test_the_fingerprint_ignores_the_receipt_itself(receipt):
    """Otherwise writing the receipt would invalidate the receipt."""
    before = fingerprint()
    tagged = receipt("whatever", green=True)
    assert fingerprint(tagged) == before


def test_a_red_receipt_is_rejected(receipt):
    tagged = receipt(fingerprint(), green=False)
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "not green" in result.stderr


def test_a_green_receipt_with_plugin_unchanged_passes(receipt):
    tagged = receipt(fingerprint(), green=True)
    assert push("refs/tags/pipeline--v0.3.0", local_ref=tagged).returncode == 0


# `eval.sh --case X` writes a receipt too, and a single-case run is trivially green.
def test_a_receipt_covering_only_some_cases_is_rejected(receipt):
    tagged = receipt(fingerprint(), green=True, cases_total=1)
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "run the whole suite" in result.stderr


# The gate runs on the model consumers work on; a cheaper --model is for drafting cases.
def test_a_model_override_receipt_is_rejected(receipt):
    tagged = receipt(fingerprint(), green=True, model="sonnet")
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "--model sonnet" in result.stderr
    assert "default model" in result.stderr


def test_a_receipt_without_a_model_is_rejected(receipt):
    tagged = receipt(fingerprint(), green=True, model=None)
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "does not record the model" in result.stderr


def write_receipt(tmp_path, *eval_args: str, env: dict | None = None):
    out = tmp_path / "receipt.json"
    environ = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_MODEL"}
    environ.update(env or {})
    result = subprocess.run(
        [
            sys.executable,
            str(EVAL_RECEIPT),
            "write",
            str(RESULT),
            str(out),
            "--commit",
            "c0ffee",
            "--version",
            "0.0.0",
            "--fingerprint",
            "f1",
            "--",
            *eval_args,
        ],
        capture_output=True,
        text=True,
        env=environ,
    )
    return result, json.loads(out.read_text())


# A case with several runs counts by majority; the fixture holds a case at 2 of 3, one at
# 1 of 3 and one at 1 of 1, as `claude plugin eval --json` reports them.
def test_two_of_three_runs_count_as_passed(tmp_path):
    _, written = write_receipt(tmp_path)
    assert written["cases"]["two-of-three"] == {
        "runs": 3,
        "passed": 2,
        "errors": 0,
        "verdict": "pass",
    }
    assert written["cases"]["one-of-one"] == {
        "runs": 1,
        "passed": 1,
        "errors": 0,
        "verdict": "pass",
    }
    assert written["cases_total"] == 3
    assert written["cases_passed"] == 2


def test_one_of_three_runs_counts_as_failed(tmp_path):
    result, written = write_receipt(tmp_path)
    assert written["cases"]["one-of-three"] == {
        "runs": 3,
        "passed": 1,
        "errors": 0,
        "verdict": "fail",
    }
    assert written["green"] is False
    assert result.returncode == 1
    assert "NOT green" in result.stdout


def test_receipt_ignores_the_cli_aggregate(tmp_path):
    """Under the CLI's default threshold a 2-of-3 case scores below 1.0 and fails."""
    assert json.loads(RESULT.read_text())["aggregates"]["casesPassed"] == 1
    _, written = write_receipt(tmp_path)
    assert written["cases_passed"] == 2


def test_a_green_result_writes_a_green_receipt(tmp_path):
    result_file = tmp_path / "green.json"
    data = json.loads(RESULT.read_text())
    data["cases"] = [case for case in data["cases"] if case["name"] != "one-of-three"]
    result_file.write_text(json.dumps(data))
    out = tmp_path / "receipt.json"
    result = subprocess.run(
        [sys.executable, str(EVAL_RECEIPT), "write", str(result_file), str(out)]
        + ["--commit", "c", "--version", "v", "--fingerprint", "f", "--"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    written = json.loads(out.read_text())
    assert written["green"] is True
    assert (written["commit"], written["plugin_version"], written["plugin_fingerprint"]) == (
        "c",
        "v",
        "f",
    )


def test_a_run_without_a_grader_verdict_is_an_error(tmp_path):
    result_file = tmp_path / "skipped.json"
    data = json.loads(RESULT.read_text())
    run = data["cases"][2]["arms"]["with"][0]
    run["skippedPaidGraders"] = True
    result_file.write_text(json.dumps(data))
    out = tmp_path / "receipt.json"
    subprocess.run(
        [sys.executable, str(EVAL_RECEIPT), "write", str(result_file), str(out)]
        + ["--commit", "c", "--version", "v", "--fingerprint", "f", "--"],
        capture_output=True,
        text=True,
    )
    assert json.loads(out.read_text())["cases"]["one-of-one"] == {
        "runs": 1,
        "passed": 0,
        "errors": 1,
        "verdict": "error",
    }


def test_receipt_records_the_model(tmp_path):
    assert write_receipt(tmp_path)[1]["model"] == "default"
    assert write_receipt(tmp_path, "--model", "sonnet")[1]["model"] == "sonnet"
    assert write_receipt(tmp_path, "--case", "x", "--model=sonnet")[1]["model"] == "sonnet"


def test_an_environment_model_counts_as_an_override(tmp_path):
    _, written = write_receipt(tmp_path, env={"ANTHROPIC_MODEL": "sonnet"})
    assert written["model"] == "sonnet"


def test_summary_prints_one_line_per_case():
    result = subprocess.run(
        [sys.executable, str(EVAL_RECEIPT), "summary", str(RESULT)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:3] == ["two-of-three 2/3", "one-of-three 1/3", "one-of-one 1/1"]
    assert lines[3].startswith("cost ")


def test_a_model_override_named_in_the_result_counts_too(tmp_path):
    """A receipt must not say `default` for a run the CLI itself reports as overridden."""
    result_file = tmp_path / "override.json"
    data = json.loads(RESULT.read_text())
    data["suite"]["modelOverride"] = "haiku"
    result_file.write_text(json.dumps(data))
    out = tmp_path / "receipt.json"
    subprocess.run(
        [sys.executable, str(EVAL_RECEIPT), "write", str(result_file), str(out)]
        + ["--commit", "c", "--version", "v", "--fingerprint", "f", "--"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_MODEL"},
    )
    assert json.loads(out.read_text())["model"] == "haiku"


def commit_with_runs(runs: int, tmp_path: Path) -> str:
    """A throwaway commit of HEAD whose first case asks for `runs` — no ref, no checkout."""
    case = sorted((ROOT / "plugin" / "evals").glob("*/case.yaml"))[0]
    text = case.read_text().replace("runs: 1", f"runs: {runs}")
    return commit_with(tmp_path, {case.relative_to(ROOT).as_posix(): text})


# `eval.sh --runs 1` would measure a `runs: 3` case once — the bypass `--model` is refused for.
def test_a_receipt_with_fewer_runs_than_case_yaml_is_rejected(receipt, tmp_path):
    parent = commit_with_runs(3, tmp_path)
    tagged = receipt(fingerprint(parent), green=True, runs=1, parent=parent)
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert "ran 1 of 3" in result.stderr
    assert "fewer runs than case.yaml" in result.stderr


def test_a_receipt_with_the_runs_case_yaml_asks_passes(receipt, tmp_path):
    parent = commit_with_runs(3, tmp_path)
    tagged = receipt(fingerprint(parent), green=True, runs=3, parent=parent)
    assert push("refs/tags/pipeline--v0.3.0", local_ref=tagged).returncode == 0


def test_a_receipt_missing_a_case_is_rejected(receipt):
    missing = sorted(path.parent.name for path in (ROOT / "plugin" / "evals").glob("*/case.yaml"))[
        0
    ]
    tagged = receipt(fingerprint(), green=True, edit=lambda written: written["cases"].pop(missing))
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 1
    assert f"{missing} ran 0 of 1" in result.stderr


def write_result(tmp_path, data: dict) -> dict:
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(data))
    out = tmp_path / "receipt.json"
    subprocess.run(
        [sys.executable, str(EVAL_RECEIPT), "write", str(result_file), str(out)]
        + ["--commit", "c", "--version", "v", "--fingerprint", "f", "--"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_MODEL"},
    )
    return json.loads(out.read_text())


def green_result() -> dict:
    data = json.loads(RESULT.read_text())
    data["cases"] = [case for case in data["cases"] if case["name"] != "one-of-three"]
    return data


# `--max-cost-usd` stops launching runs: one passing run of three must not read 1/1.
def test_runs_that_never_started_are_an_error(tmp_path):
    data = green_result()
    two_of_three = data["cases"][0]
    assert two_of_three["runsPerCase"] == 3
    two_of_three["arms"]["with"] = [run for run in two_of_three["arms"]["with"] if run["passed"]][
        :1
    ]
    written = write_result(tmp_path, data)
    assert written["cases"]["two-of-three"] == {
        "runs": 3,
        "passed": 1,
        "errors": 2,
        "verdict": "error",
    }
    assert written["green"] is False


def test_a_partial_result_is_not_green(tmp_path):
    data = green_result()
    assert write_result(tmp_path, data)["green"] is True
    data["partial"] = True
    assert write_result(tmp_path, data)["green"] is False


STUB_CLAUDE = """#!/usr/bin/env bash
# Stands in for `claude plugin eval`: logs its arguments, then writes the canned result where
# --json points, keeping only the case --case names when one is given. A case named in
# STUB_SKIP (space-separated) leaves no result file, as a call the CLI aborted.
echo "$*" >> "$STUB_LOG"
echo "$TMPDIR" > "$STUB_LOG.tmpdir"
args=("$@")
out=""
only=""
for ((i = 0; i < ${#args[@]}; i++)); do
  [[ "${args[i]}" == "--json" ]] && out="${args[i + 1]}"
  [[ "${args[i]}" == "--case" ]] && only="${args[i + 1]}"
done
[[ -n "$only" && " ${STUB_SKIP:-} " == *" $only "* ]] && exit 1
python3 - "$STUB_RESULT" "$out" "$only" <<'PY'
import fnmatch, json, sys

data = json.load(open(sys.argv[1]))
if sys.argv[3]:
    data["cases"] = [c for c in data["cases"] if fnmatch.fnmatch(c["name"], sys.argv[3])]
json.dump(data, open(sys.argv[2], "w"))
PY
"""

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env or {**os.environ, **GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def eval_repo(tmp_path, cases: dict[str, int] | None = None, result: dict | None = None):
    """A copy of the repository layout with stubs for `claude`, `socat` and `bwrap`, and one
    commit. `cases` is {case name: runs asked}; returns (repo, env). The stub logs every
    call to tmp_path/claude.log."""
    cases = {"two-of-three": 3, "one-of-one": 1} if cases is None else cases
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "plugin" / ".claude-plugin").mkdir(parents=True)
    (repo / "plugin" / "evals").mkdir()
    for name in ["eval.sh", "eval_receipt.py"]:
        (repo / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    (repo / "plugin" / ".claude-plugin" / "plugin.json").write_text('{"version": "9.9.9"}')
    for name, runs in cases.items():
        (repo / "plugin" / "evals" / name).mkdir()
        (repo / "plugin" / "evals" / name / "case.yaml").write_text(f"name: {name}\nruns: {runs}\n")
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        git(repo, *command)

    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in [("claude", STUB_CLAUDE), ("socat", "#!/bin/sh\n"), ("bwrap", "#!/bin/sh\n")]:
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(green_result() if result is None else result))
    (tmp_path / "claude.log").write_text("")
    env = {k: v for k, v in {**os.environ, **GIT_ENV}.items() if k != "ANTHROPIC_MODEL"}
    env.update(
        PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}",
        STUB_RESULT=str(result_file),
        STUB_LOG=str(tmp_path / "claude.log"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        TMPDIR="/tmp",
        EVAL_USERNS_SYSCTL=str(apparmor_host(tmp_path, sysctl="0")),
        EVAL_APPARMOR_PROFILES=str(tmp_path / "apparmor" / "profiles"),
    )
    return repo, env


def apparmor_host(tmp_path, sysctl: str, profiles: tuple[str, ...] = ("unprivileged_userns",)):
    """An AppArmor state as eval.sh reads it: the sysctl file and one directory per loaded
    profile holding its name; returns the sysctl path."""
    root = tmp_path / "apparmor"
    (root / "profiles").mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(profiles):
        (root / "profiles" / f"{name}.{index}").mkdir(exist_ok=True)
        (root / "profiles" / f"{name}.{index}" / "name").write_text(name + "\n")
    (root / "sysctl").write_text(sysctl + "\n")
    return root / "sysctl"


def run_eval(repo, env, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(repo / "scripts" / "eval.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
    )


def claude_calls(tmp_path) -> list[str]:
    return (tmp_path / "claude.log").read_text().splitlines()


# `-- "$@"` is the only path by which `--model` reaches the receipt; run eval.sh itself,
# with stubs for the CLI and the sandbox backend, in a copy of the repository layout.
@pytest.mark.parametrize(("args", "model"), [((), "default"), (("--model", "sonnet"), "sonnet")])
def test_eval_sh_passes_the_model_to_the_receipt(tmp_path, args, model):
    repo, env = eval_repo(tmp_path)
    run = run_eval(repo, env, *args)
    assert run.returncode == 0, run.stderr
    written = json.loads((repo / "plugin" / "evals" / "last-run.json").read_text())
    assert written["model"] == model
    assert written["plugin_version"] == "9.9.9"


# AC16: an untracked file is part of what ran, and the fingerprint would not see it.
def test_eval_sh_refuses_untracked_files_under_plugin(tmp_path):
    repo, env = eval_repo(tmp_path)
    (repo / "plugin" / "new-file.md").write_text("not committed\n")
    run = run_eval(repo, env)
    assert run.returncode == 1
    assert "uncommitted or untracked" in run.stderr
    assert claude_calls(tmp_path) == []


# The CLI denies the sandbox writes to /tmp, which wins over the workspace it builds under
# $TMPDIR: the run has to start with a TMPDIR outside it.
@pytest.mark.parametrize("tmpdir", ["/tmp", "/tmp/claude-1000", "/var/tmp", "/dev/shm"])
def test_eval_sh_moves_a_tmpdir_under_a_denied_root(tmp_path, tmpdir):
    repo, env = eval_repo(tmp_path)
    run = run_eval(repo, env | {"TMPDIR": tmpdir})
    assert run.returncode == 0, run.stderr
    seen = (tmp_path / "claude.log.tmpdir").read_text().strip()
    assert seen == str(tmp_path / "cache" / "pipeline-eval")
    assert Path(seen).is_dir()


# pytest's tmp_path lives under /tmp itself, so the kept TMPDIR is made inside the checkout.
def test_eval_sh_keeps_a_tmpdir_outside_the_denied_roots(tmp_path):
    if ROOT.as_posix().startswith(("/tmp/", "/var/tmp/", "/dev/shm/")):
        pytest.skip("the checkout itself is under a denied root")
    repo, env = eval_repo(tmp_path)
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".eval-tmpdir-") as own:
        run = run_eval(repo, env | {"TMPDIR": own})
        assert run.returncode == 0, run.stderr
        assert (tmp_path / "claude.log.tmpdir").read_text().strip() == own


# A host that refuses a nested user namespace leaves every case without a shell; the free
# check stops the run before the first paid call and says how to lift the restriction.
@pytest.mark.parametrize(
    ("sysctl", "profiles", "reason"),
    [
        ("1", ("unprivileged_userns",), "apparmor_restrict_unprivileged_userns is 1"),
        ("0", ("bwrap", "unpriv_bwrap"), "profile bwrap"),
    ],
)
def test_eval_sh_stops_while_apparmor_restricts_the_sandbox(tmp_path, sysctl, profiles, reason):
    repo, env = eval_repo(tmp_path)
    apparmor_host(tmp_path, sysctl, profiles)
    run = run_eval(repo, env)
    assert run.returncode == 1
    assert reason in run.stderr
    assert "apparmor_parser -R" in run.stderr
    assert claude_calls(tmp_path) == []
    assert not (repo / "plugin" / "evals" / "last-run.json").exists()


# A host without AppArmor has neither file, and nothing to lift.
def test_eval_sh_runs_on_a_host_without_apparmor(tmp_path):
    repo, env = eval_repo(tmp_path)
    missing = tmp_path / "no-apparmor"
    run = run_eval(
        repo,
        env
        | {
            "EVAL_USERNS_SYSCTL": str(missing / "sysctl"),
            "EVAL_APPARMOR_PROFILES": str(missing / "profiles"),
        },
    )
    assert run.returncode == 0, run.stderr
    assert len(claude_calls(tmp_path)) == 1


def verdict_run(verdict: str) -> dict:
    limit = "exit 1: You've hit your session limit"
    return {
        "pass": {"score": 1, "error": None, "skippedPaidGraders": False, "graders": []},
        "fail": {"score": 0, "error": None, "skippedPaidGraders": False, "graders": []},
        "error": {"score": 0, "error": limit, "skippedPaidGraders": False, "graders": []},
    }[verdict]


def result_of(**cases: str) -> dict:
    """A raw result where each named case ran once with the given verdict."""
    data = green_result()
    data["cases"] = [
        {"name": name, "runsPerCase": 1, "arms": {"with": [verdict_run(verdict)]}}
        for name, verdict in cases.items()
    ]
    return data


def stored_receipt(repo: Path, fingerprint_of: str = "HEAD", **cases: str) -> Path:
    """Write a receipt of {case: verdict} for the repo's plugin/ as it is committed."""
    path = repo / "plugin" / "evals" / "last-run.json"
    path.write_text(
        json.dumps(
            {
                "plugin_fingerprint": fingerprint(fingerprint_of, repo),
                "model": "default",
                "green": False,
                "cases_total": len(cases),
                "cases": {
                    name: {
                        "runs": 1,
                        "passed": int(verdict == "pass"),
                        "errors": int(verdict == "error"),
                        "verdict": verdict,
                    }
                    for name, verdict in cases.items()
                },
            }
        )
    )
    return path


FOUR = {"ok": 1, "bad": 1, "limited": 1, "new": 1}


# AC11 and AC5: only the errored and the missing cases run, and a failed one stays failed.
def test_eval_sh_rerun_errors_runs_only_errored_and_missing_cases(tmp_path):
    repo, env = eval_repo(
        tmp_path, FOUR, result_of(ok="pass", bad="pass", limited="pass", new="pass")
    )
    receipt_path = stored_receipt(repo, ok="pass", bad="fail", limited="error")
    run = run_eval(repo, env, "--rerun-errors", "--max-cost-usd", "2")
    calls = claude_calls(tmp_path)
    assert len(calls) == 2, calls
    assert " --case limited " in calls[0] + " " and " --case new " in calls[1] + " "
    assert all("--rerun-errors" not in call and "--max-cost-usd 2" in call for call in calls)
    written = json.loads(receipt_path.read_text())
    assert {name: entry["verdict"] for name, entry in written["cases"].items()} == {
        "ok": "pass",
        "bad": "fail",
        "limited": "pass",
        "new": "pass",
    }
    assert written["green"] is False
    assert run.returncode == 1
    assert "failed: bad" in run.stdout
    assert "five-run measurement policy" in run.stdout


def test_eval_sh_rerun_errors_finishes_a_green_receipt(tmp_path):
    repo, env = eval_repo(
        tmp_path, FOUR, result_of(ok="pass", bad="pass", limited="pass", new="pass")
    )
    receipt_path = stored_receipt(repo, ok="pass", bad="pass", limited="error")
    run = run_eval(repo, env, "--rerun-errors")
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads(receipt_path.read_text())["green"] is True


def test_eval_sh_rerun_errors_refuses_another_plugin_state(tmp_path):
    repo, env = eval_repo(tmp_path, FOUR)
    stored_receipt(repo, ok="pass", limited="error")
    (repo / "plugin" / "changed.md").write_text("later\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change plugin")
    run = run_eval(repo, env, "--rerun-errors")
    assert run.returncode == 1
    assert "fingerprint" in run.stderr
    assert claude_calls(tmp_path) == []


def test_eval_sh_rerun_errors_with_nothing_to_rerun_does_not_run(tmp_path):
    repo, env = eval_repo(tmp_path, FOUR)
    stored_receipt(repo, ok="pass", bad="fail", limited="pass", new="pass")
    run = run_eval(repo, env, "--rerun-errors")
    assert run.returncode == 0
    assert "nothing to re-run" in run.stderr
    assert claude_calls(tmp_path) == []


# A call that leaves no result file skips its case and the others still land.
def test_eval_sh_rerun_errors_skips_a_call_without_a_result(tmp_path):
    repo, env = eval_repo(
        tmp_path, FOUR, result_of(ok="pass", bad="pass", limited="pass", new="pass")
    )
    receipt_path = stored_receipt(repo, ok="pass", bad="pass", limited="error")
    run = run_eval(repo, {**env, "STUB_SKIP": "new"}, "--rerun-errors")
    assert len(claude_calls(tmp_path)) == 2
    assert "new produced no result" in run.stderr
    written = json.loads(receipt_path.read_text())
    assert written["cases"]["limited"]["verdict"] == "pass"
    assert "new" not in written["cases"]
    assert written["green"] is False
    assert run.returncode == 1


def test_eval_sh_with_no_result_at_all_leaves_the_receipt(tmp_path):
    repo, env = eval_repo(tmp_path, FOUR)
    receipt_path = stored_receipt(repo, ok="pass", bad="pass", limited="error")
    before = receipt_path.read_text()
    run = run_eval(repo, {**env, "STUB_SKIP": "limited new"}, "--rerun-errors")
    assert len(claude_calls(tmp_path)) == 2
    assert run.returncode == 1
    assert "produced no result file; nothing to record" in run.stderr
    assert receipt_path.read_text() == before


# AC11: a re-run on another model would replace the default receipt and lose its results.
def test_eval_sh_rerun_errors_refuses_another_model(tmp_path):
    repo, env = eval_repo(tmp_path, FOUR)
    receipt_path = stored_receipt(repo, ok="pass", limited="error")
    before = receipt_path.read_text()
    run = run_eval(repo, env, "--rerun-errors", "--model", "sonnet")
    assert run.returncode == 1
    assert "model" in run.stderr
    assert claude_calls(tmp_path) == []
    assert receipt_path.read_text() == before


@pytest.mark.parametrize("other", [("--case", "x"), ("--case=x",), ("--changed",)])
def test_eval_sh_rerun_errors_refuses_other_selections(tmp_path, other):
    repo, env = eval_repo(tmp_path, FOUR)
    stored_receipt(repo, ok="pass", limited="error")
    run = run_eval(repo, env, "--rerun-errors", *other)
    assert run.returncode == 1
    assert "cannot be combined" in run.stderr
    assert claude_calls(tmp_path) == []


CHANGE_CASES = {"init-keeps-manual-edits": 1, "guard-blocks-main-push": 1}


def commit_change(repo: Path, path: str) -> None:
    """Mark the current commit as origin/main, then commit a change to `path` on top."""
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")


def changed_result() -> dict:
    return result_of(**{name: "pass" for name in CHANGE_CASES})


# AC12: the diff against the merge-base with origin/main picks the cases.
def test_eval_sh_changed_runs_the_cases_of_the_diff(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    commit_change(repo, "plugin/skills/init/SKILL.md")
    run = run_eval(repo, env, "--changed", "--max-cost-usd", "2")
    calls = claude_calls(tmp_path)
    assert len(calls) == 1, calls
    assert "--case init-keeps-manual-edits " in calls[0] + " "
    assert "--changed" not in calls[0]
    written = json.loads((repo / "plugin" / "evals" / "last-run.json").read_text())
    assert list(written["cases"]) == ["init-keeps-manual-edits"]
    assert run.returncode == 1  # the receipt covers one case of two: no release from it


def test_eval_sh_without_the_option_runs_the_whole_suite(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    commit_change(repo, "plugin/skills/init/SKILL.md")
    run = run_eval(repo, env)
    calls = claude_calls(tmp_path)
    assert len(calls) == 1 and "--case" not in calls[0]
    assert run.returncode == 0, run.stdout + run.stderr


# A file moved out of a skill changed that skill: the old path counts, not only the new one.
def test_eval_sh_changed_sees_a_file_moved_out_of_a_skill(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    skill = repo / "plugin" / "skills" / "init" / "notes.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("a long enough body for git to detect the rename\n" * 5)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add notes")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "plugin" / "docs").mkdir()
    git(repo, "mv", "plugin/skills/init/notes.md", "plugin/docs/notes.md")
    git(repo, "commit", "-q", "-m", "move notes")
    run = run_eval(repo, env, "--changed")
    calls = claude_calls(tmp_path)
    assert len(calls) == 1, run.stderr
    assert "--case init-keeps-manual-edits " in calls[0] + " "


# git quotes a non-ASCII path by default, and a quoted path matches no rule at all.
def test_eval_sh_changed_reads_a_non_ascii_path(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    commit_change(repo, "plugin/skills/init/café-ñ.md")
    run = run_eval(repo, env, "--changed")
    calls = claude_calls(tmp_path)
    assert len(calls) == 1, run.stderr
    assert "--case init-keeps-manual-edits " in calls[0] + " "


# AC15: no origin/main, or no case to run, ends with a message and without a run.
def test_eval_sh_changed_without_origin_main_does_not_run(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    run = run_eval(repo, env, "--changed")
    assert run.returncode == 1
    assert "origin/main" in run.stderr
    assert claude_calls(tmp_path) == []


def test_eval_sh_changed_with_no_case_does_not_run(tmp_path):
    repo, env = eval_repo(tmp_path, CHANGE_CASES, changed_result())
    commit_change(repo, "plugin/README.md")
    run = run_eval(repo, env, "--changed")
    assert run.returncode == 0
    assert "no eval case" in run.stderr
    assert claude_calls(tmp_path) == []


# AC17: what ships is the tagged commit, not whatever the working tree holds.
def test_the_hook_reads_the_receipt_from_the_tagged_commit(receipt):
    red_tree = json.dumps({"plugin_fingerprint": fingerprint(), "green": False}) + "\n"
    # A green receipt in the working tree cannot vouch for a red one in the tagged commit.
    tagged = receipt(fingerprint(), green=False, working=json.dumps({"green": True}))
    refused = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert refused.returncode == 1
    assert "not green" in refused.stderr
    # And a red working tree does not block a tagged commit with a green receipt.
    tagged = receipt(fingerprint(), green=True, working=red_tree)
    assert push("refs/tags/pipeline--v0.3.0", local_ref=tagged).returncode == 0


def with_runs(data: dict, suite: dict[str, int]) -> dict:
    """Give each case of a `result_of` result as many runs as its case.yaml asks."""
    for case in data["cases"]:
        case["runsPerCase"] = suite[case["name"]]
        case["arms"]["with"] = case["arms"]["with"] * suite[case["name"]]
    return data


# AC10: a suite assembled from several runs on one plugin state is a release receipt.
def test_a_suite_merged_from_several_runs_passes_the_hook(tmp_path):
    suite = eval_receipt.suite_cases(str(ROOT / "plugin" / "evals"))
    names = sorted(suite)
    assert len(names) >= 4
    first = with_runs(
        result_of(**{n: ("pass" if i < len(names) - 3 else "error") for i, n in enumerate(names)}),
        suite,
    )
    second = with_runs(result_of(**{n: "pass" for n in names[-3:]}), suite)
    out = tmp_path / "merged.json"
    for index, data in enumerate([first, second]):
        raw = tmp_path / f"raw{index}.json"
        raw.write_text(json.dumps(data))
        done = subprocess.run(
            [sys.executable, str(EVAL_RECEIPT), "write", str(raw), str(out)]
            + ["--commit", "c", "--version", "0.3.0", "--fingerprint", fingerprint()]
            + ["--evals-dir", str(ROOT / "plugin" / "evals"), "--"],
            capture_output=True,
            text=True,
        )
        assert done.returncode == (1 if index == 0 else 0), done.stdout
    merged = json.loads(out.read_text())
    assert merged["green"] is True and merged["cases_total"] == len(names)

    tagged = commit_with(tmp_path, {RECEIPT_PATH: out.read_text()})
    result = push("refs/tags/pipeline--v0.3.0", local_ref=tagged)
    assert result.returncode == 0, result.stderr
