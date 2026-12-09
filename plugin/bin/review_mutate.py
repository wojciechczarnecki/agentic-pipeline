#!/usr/bin/env python3
# Applies the final review's mutations one at a time to the working tree, runs the configured
# test command after each, restores the file and records one result per mutation.
# Usage: review_mutate.py <mutations.json> --out <results.json>
# A mutation is {"id", "file", "old", "new", "tests": [...] (optional), "rule" (optional)}.
# The test command is `review.testCommand` of .claude/workflow.json with the mutation's test
# files appended, run without a shell; exit 0 is GREEN, a code in `review.redExitCodes`
# (default [1]) is RED, any other code is ERROR.
# Exit codes: 0 — the call finished; 2 — refused before any change; 3 — a tracked change was
# left in the tree; 4 — `review.testCommand` is not set.
import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workflow_config  # noqa: E402

RUN_SECONDS = 300
FAILURE_START = re.compile(r"^(FAILED |ERROR |FAIL:|ERROR:|E {3}|Traceback)|\w(Error|Exception):")
EXCEPTION_LINE = re.compile(r"\w+(Error|Exception):")


class RefusedError(Exception):
    pass


def now() -> float:
    return time.monotonic()


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def repository_root() -> Path:
    done = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if done.returncode != 0:
        raise RefusedError("not inside a git repository")
    return Path(done.stdout.strip()).resolve()


def dirty_paths(root: Path) -> list[str]:
    done = git(root, "status", "--porcelain", "--untracked-files=no")
    return [line[3:] for line in done.stdout.splitlines() if line.strip()]


def is_tracked(root: Path, relative: str) -> bool:
    return git(root, "ls-files", "--error-unmatch", "--", relative).returncode == 0


def load_mutations(path: str) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise RefusedError(f"{path}: cannot be read as JSON ({exc})") from None
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise RefusedError("the mutation list has to be a JSON list of objects")
    seen = set()
    for item in data:
        ident = item.get("id")
        if not isinstance(ident, str) or not ident:
            raise RefusedError("every mutation needs a non-empty string `id`")
        if ident in seen:
            raise RefusedError(f"the mutation id `{ident}` occurs more than once")
        seen.add(ident)
        for key in ("file", "new"):
            if not isinstance(item.get(key), str):
                raise RefusedError(f"mutation `{ident}`: `{key}` has to be a string")
        if not isinstance(item.get("old"), str) or not item["old"]:
            raise RefusedError(f"mutation `{ident}`: `old` has to be a non-empty string")
        tests = item.get("tests", [])
        if not isinstance(tests, list) or not all(isinstance(entry, str) for entry in tests):
            raise RefusedError(f"mutation `{ident}`: `tests` has to be a list of strings")
    return data


def refusal(root: Path, item: dict, protected: Path | None) -> tuple[Path | None, str]:
    target = (root / item["file"]).resolve()
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None, "the file lies outside the repository"
    if not is_tracked(root, relative.as_posix()):
        return None, "the file is not tracked by git"
    if relative.parts[:1] == (".claude",):
        return None, "files under .claude/ are never mutated"
    if protected is not None and (target == protected or protected in target.parents):
        return None, "files under the git hooks directory are never mutated"
    for entry in item.get("tests", []):
        path = entry.split("::")[0]
        if entry.startswith("-"):
            return None, f"the test argument `{entry}` looks like an option"
        resolved = (root / path).resolve()
        try:
            inside = resolved.relative_to(root).as_posix()
        except ValueError:
            return None, f"the test file `{path}` lies outside the repository"
        if not is_tracked(root, inside):
            return None, f"the test file `{path}` is not tracked by git"
    return target, ""


def summarise(output: str) -> str:
    lines = [line.rstrip() for line in output.splitlines()]
    first = next((line for line in lines if FAILURE_START.search(line)), None)
    if first is None:
        tail = [line.strip() for line in lines if line.strip()][-3:]
        return " | ".join(tail)[:300]
    detail = first.strip()
    error = next((line for line in lines if EXCEPTION_LINE.search(line)), None)
    if error is not None and error.strip() != detail:
        detail = f"{detail} | {error.strip()}"
    return detail[:300]


def run_tests(argv: list[str], cwd: Path, timeout: float) -> tuple[int | None, str]:
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        return None, output
    return proc.returncode, output


def write_out(path: Path, results: list[dict], elapsed: float) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"elapsed_seconds": round(elapsed, 1), "results": results}))
    os.replace(temporary, path)


def result_of(item: dict, status: str, detail: str, code: int | None, seconds: float) -> dict:
    return {
        "id": item["id"],
        "file": item["file"],
        "rule": item.get("rule", ""),
        "status": status,
        "detail": detail,
        "exit_code": code,
        "seconds": round(seconds, 1),
    }


def mutate_one(root: Path, target: Path, item: dict, command: list[str], red: list[int]) -> dict:
    original = target.read_bytes()
    old = item["old"].encode()
    count = original.count(old)
    if count != 1:
        return result_of(item, "NOT_APPLIED", f"`old` occurs {count} times, not once", None, 0)
    started = now()
    try:
        target.write_bytes(original.replace(old, item["new"].encode()))
        code, output = run_tests(command + item.get("tests", []), root, RUN_SECONDS)
    finally:
        target.write_bytes(original)
        if target.read_bytes() != original:
            raise RefusedError(f"{item['file']} could not be restored")
    seconds = now() - started
    if code is None:
        return result_of(item, "ERROR", f"timed out after {RUN_SECONDS} s", None, seconds)
    status = "GREEN" if code == 0 else "RED" if code in red else "ERROR"
    detail = "" if status == "GREEN" else summarise(output)
    return result_of(item, status, detail, code, seconds)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="review_mutate.py")
    parser.add_argument("mutations")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        root = repository_root()
        mutations = load_mutations(args.mutations)
        out = Path(args.out).resolve()
        if out == root or root in out.parents:
            raise RefusedError(
                "--out has to lie outside the repository, or it would dirty the tree"
            )
    except RefusedError as exc:
        print(f"review_mutate: {exc}", file=sys.stderr)
        return 2
    config, problems = workflow_config.load_sections(root)
    for problem in problems:
        print(f"review_mutate: workflow.json: {problem}", file=sys.stderr)
    command_text = config.get("review.testCommand")
    if not command_text:
        print(
            "review_mutate: `review.testCommand` is not set in .claude/workflow.json; "
            "nothing was changed",
            file=sys.stderr,
        )
        return 4
    dirty = dirty_paths(root)
    if dirty:
        print(
            "review_mutate: the tree must be clean before mutating; modified: " + ", ".join(dirty),
            file=sys.stderr,
        )
        return 2
    command = shlex.split(command_text)
    red = config.get("review.redExitCodes", [1])
    hooks = config.get("gitHooksDir")
    protected = (root / hooks).resolve() if hooks else None
    results: list[dict] = []
    started = now()
    for item in mutations:
        target, reason = refusal(root, item, protected)
        if target is None:
            results.append(result_of(item, "NOT_APPLIED", reason, None, 0))
        else:
            try:
                results.append(mutate_one(root, target, item, command, red))
            except RefusedError as exc:
                print(f"review_mutate: {exc}", file=sys.stderr)
                write_out(Path(args.out), results, now() - started)
                return 3
            left = dirty_paths(root)
            if left:
                write_out(Path(args.out), results, now() - started)
                print("review_mutate: tracked changes left: " + ", ".join(left), file=sys.stderr)
                return 3
        write_out(Path(args.out), results, now() - started)
    counts: dict[str, int] = {}
    for entry in results:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    print(", ".join(f"{status} {n}" for status, n in sorted(counts.items())) + "; done")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
