#!/usr/bin/env python3
# Applies the final review's mutations one at a time to the working tree, runs the configured
# test command after each, restores the file and records one result per mutation.
# Usage: review_mutate.py <mutations.json> --out <results.json>
# A mutation is {"id", "file", "old", "new", "tests": [...] (optional), "rule" (optional)}.
# The test command is `review.testCommand` of .claude/workflow.json with the mutation's test
# files appended, run without a shell; exit 0 is GREEN, a code in `review.redExitCodes`
# (default [1]) is RED, any other code is ERROR.
# Budget: no run starts after CALL_SECONDS of one call, a call ends within HARD_SECONDS, and
# the calls that share one --out file stop after TOTAL_SECONDS; what was not run is
# NOT_REACHED, and a second call with the same --out runs only those ids.
# Each result carries a fingerprint of its mutation, so an --out written for another list is
# refused instead of being reported as this list's results.
# Exit codes: 0 — the call finished; 2 — refused before any change; 3 — a tracked change was
# left in the tree; 4 — `review.testCommand` is not set; 128+n — interrupted by signal n (the
# file is restored first).
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workflow_config  # noqa: E402

CALL_SECONDS = 480
RUN_SECONDS = 300
HARD_SECONDS = 540
TOTAL_SECONDS = 1800
GRACE_SECONDS = 5
MAX_MUTATIONS = 40
# A mutated source gets an mtime this far from the original's, so a bytecode cache keyed on
# the source's mtime and size (CPython's .pyc) never takes one for the other.
MTIME_SHIFT_NS = 2_000_000_000
FAILURE_START = re.compile(r"^(FAILED |ERROR |FAIL:|ERROR:|E {3}|Traceback)|\w(Error|Exception):")
EXCEPTION_LINE = re.compile(r"\w+(Error|Exception):")


class RefusedError(Exception):
    pass


class SignalInterruptError(Exception):
    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


class Signals:
    armed = False
    pending = 0

    @classmethod
    def handle(cls, signum, frame):
        if cls.armed:
            cls.armed = False
            raise SignalInterruptError(signum)
        cls.pending = signum


def now() -> float:
    return time.monotonic()


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    argv = ["git", "--literal-pathspecs", "-C", str(root), *args]
    return subprocess.run(argv, capture_output=True, text=True)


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
    if len(data) > MAX_MUTATIONS:
        raise RefusedError(f"at most {MAX_MUTATIONS} mutations per review; got {len(data)}")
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
        for text in (ident, item["file"], item["old"], item["new"], *tests):
            try:
                text.encode()
            except UnicodeEncodeError:
                raise RefusedError(f"mutation `{ident}`: the text is not valid UTF-8") from None
    return data


def fingerprint(item: dict) -> str:
    fields = [item["file"], item["old"], item["new"], item.get("tests", [])]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:16]


def refusal(root: Path, item: dict, protected: Path | None) -> tuple[Path | None, str]:
    target = (root / item["file"]).resolve()
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None, "the file lies outside the repository"
    if not target.is_file():
        return None, "the path is not a file"
    if not is_tracked(root, relative.as_posix()):
        return None, "the file is not tracked by git"
    if relative.parts[:1] == (".claude",):
        return None, "files under .claude/ are never mutated"
    if protected is not None and (target == protected or protected in target.parents):
        return None, "files under the git hooks directory are never mutated"
    try:
        count = target.read_bytes().count(item["old"].encode())
    except OSError as exc:
        return None, f"the file cannot be read ({exc.strerror})"
    if count != 1:
        return None, f"`old` occurs {count} times, not once"
    for entry in item.get("tests", []):
        path = entry.split("::")[0]
        if entry.startswith("-"):
            return None, f"the test argument `{entry}` looks like an option"
        try:
            inside = (root / path).resolve().relative_to(root).as_posix()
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


def kill_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def stop_group(proc: subprocess.Popen) -> None:
    kill_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    kill_group(proc.pid, signal.SIGKILL)
    proc.wait()


# The output goes to a file, not a pipe: a background child that keeps a pipe open would
# hold the call until the run's timeout although the test command itself has exited.
def run_tests(argv: list[str], cwd: Path, timeout: float) -> tuple[int | None, str]:
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryFile() as sink:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=sink,
            stderr=subprocess.STDOUT,
            env=environment,
            start_new_session=True,
        )
        code: int | None
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        except BaseException:
            stop_group(proc)
            raise
        if code is None:
            stop_group(proc)
        else:
            kill_group(proc.pid, signal.SIGKILL)
        sink.seek(0)
        output = sink.read().decode("utf-8", errors="replace")
    return code, output


def write_out(path: Path, records: dict[str, dict], elapsed: float) -> None:
    temporary = path.with_name(path.name + ".tmp")
    body = {"elapsed_seconds": round(elapsed, 1), "results": list(records.values())}
    temporary.write_text(json.dumps(body))
    os.replace(temporary, path)


def read_out(path: Path, mutations: list[dict]) -> tuple[dict[str, dict], float]:
    if not path.exists():
        return {}, 0.0
    try:
        data = json.loads(path.read_text())
        records = {r["id"]: r for r in data["results"]}
        elapsed = float(data["elapsed_seconds"])
    except (OSError, ValueError, KeyError, TypeError):
        raise RefusedError(f"{path}: is not a results file of this script") from None
    prints = {item["id"]: fingerprint(item) for item in mutations}
    for ident, record in records.items():
        if prints.get(ident) != record.get("fingerprint"):
            raise RefusedError(
                f"{path}: holds results of another mutation list (`{ident}` differs); "
                "start the review with a new --out"
            )
    return records, elapsed


def result_of(item: dict, status: str, detail: str, code: int | None, seconds: float) -> dict:
    return {
        "id": item["id"],
        "fingerprint": fingerprint(item),
        "file": item["file"],
        "rule": item.get("rule", ""),
        "status": status,
        "detail": detail,
        "exit_code": code,
        "seconds": round(seconds, 1),
    }


def restore(target: Path, original: bytes, times: os.stat_result) -> None:
    target.write_bytes(original)
    os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns))


def mutate_one(
    root: Path, target: Path, item: dict, command: list[str], red: list[int], timeout: float
) -> dict:
    original = target.read_bytes()
    times = target.stat()
    started = now()
    failure = ""
    try:
        target.write_bytes(original.replace(item["old"].encode(), item["new"].encode()))
        os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns + MTIME_SHIFT_NS))
        Signals.armed = True
        code, output = run_tests(command + item.get("tests", []), root, timeout)
    except OSError as exc:
        failure = f"the test command could not be started: {exc}"
    finally:
        Signals.armed = False
        restore(target, original, times)
        if target.read_bytes() != original:
            raise RefusedError(f"{item['file']} could not be restored")
    seconds = now() - started
    if failure:
        return result_of(item, "ERROR", failure, None, seconds)
    if code is None and timeout >= RUN_SECONDS:
        return result_of(item, "ERROR", f"timed out after {RUN_SECONDS} s", None, seconds)
    if code is None:
        return result_of(item, "NOT_REACHED", "the review's time budget ran out", None, seconds)
    status = "GREEN" if code == 0 else "RED" if code in red else "ERROR"
    detail = "" if status == "GREEN" else summarise(output)
    return result_of(item, status, detail, code, seconds)


def parse(argv: list[str]) -> tuple[Path, list[dict], Path]:
    parser = argparse.ArgumentParser(prog="review_mutate.py")
    parser.add_argument("mutations")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    root = repository_root()
    mutations = load_mutations(args.mutations)
    out = Path(args.out).resolve()
    if out == root or root in out.parents:
        raise RefusedError("--out has to lie outside the repository, or it would dirty the tree")
    if not out.parent.is_dir():
        raise RefusedError(f"--out: the directory {out.parent} does not exist")
    return root, mutations, out


def test_command(root: Path, text: str) -> list[str]:
    try:
        argv = shlex.split(text)
    except ValueError as exc:
        raise RefusedError(f"`review.testCommand` cannot be split into arguments ({exc})") from None
    if not argv:
        raise RefusedError("`review.testCommand` is empty")
    program = argv[0]
    found = (
        os.access(root / program, os.X_OK) and (root / program).is_file()
        if "/" in program
        else shutil.which(program) is not None
    )
    if not found:
        raise RefusedError(f"`review.testCommand`: the program `{program}` is not found")
    return argv


def summary(records: dict[str, dict], total_elapsed: float) -> str:
    counts: dict[str, int] = {}
    for entry in records.values():
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    line = ", ".join(f"{status} {n}" for status, n in sorted(counts.items()))
    if "NOT_REACHED" not in counts:
        return f"{line}; done"
    if total_elapsed >= TOTAL_SECONDS:
        return f"{line}; total budget spent"
    return f"{line}; run again with the same --out"


def pending_ids(mutations: list[dict], records: dict[str, dict]) -> list[dict]:
    return [
        m
        for m in mutations
        if records.get(m["id"], {}).get("status", "NOT_REACHED") == "NOT_REACHED"
    ]


def stop_after_exit_3(mutations: list[dict], records: dict[str, dict]) -> None:
    for rest in pending_ids(mutations, records):
        records[rest["id"]] = result_of(rest, "NOT_REACHED", "stopped after exit 3", None, 0)


def process(root, item, protected, command, red, records, previous, started) -> None:
    target, reason = refusal(root, item, protected)
    if target is None:
        records[item["id"]] = result_of(item, "NOT_APPLIED", reason, None, 0)
        return
    call_elapsed = now() - started
    total = previous + call_elapsed
    timeout = min(RUN_SECONDS, HARD_SECONDS - call_elapsed, TOTAL_SECONDS - total)
    if call_elapsed >= CALL_SECONDS or timeout <= 0:
        why = "total budget spent" if total >= TOTAL_SECONDS else "call budget spent"
        records[item["id"]] = result_of(item, "NOT_REACHED", why, None, 0)
        return
    records[item["id"]] = mutate_one(root, target, item, command, red, timeout)


def main(argv: list[str]) -> int:
    try:
        root, mutations, out = parse(argv)
        config, problems = workflow_config.load_sections(root)
    except (RefusedError, workflow_config.ConfigError) as exc:
        print(f"review_mutate: {exc}", file=sys.stderr)
        return 2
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
    try:
        command = test_command(root, command_text)
        records, previous = read_out(out, mutations)
    except RefusedError as exc:
        print(f"review_mutate: {exc}", file=sys.stderr)
        return 2
    red = config.get("review.redExitCodes", [1])
    hooks = config.get("gitHooksDir")
    protected = (root / hooks).resolve() if hooks else None
    started = now()
    handlers = {}
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        handlers[number] = signal.signal(number, Signals.handle)
    Signals.pending = 0
    current: dict | None = None
    try:
        for item in pending_ids(mutations, records):
            current = item
            if Signals.pending:
                raise SignalInterruptError(Signals.pending)
            process(root, item, protected, command, red, records, previous, started)
            current = None
            write_out(out, records, previous + now() - started)
            left = dirty_paths(root)
            if left:
                print("review_mutate: tracked changes left: " + ", ".join(left), file=sys.stderr)
                stop_after_exit_3(mutations, records)
                write_out(out, records, previous + now() - started)
                return 3
    except RefusedError as exc:
        stop_after_exit_3(mutations, records)
        write_out(out, records, previous + now() - started)
        print(f"review_mutate: {exc}", file=sys.stderr)
        return 3
    except SignalInterruptError as exc:
        for item in mutations:
            if records.get(item["id"], {}).get("status", "NOT_REACHED") == "NOT_REACHED":
                why = (
                    "interrupted" if item is not current else f"interrupted by signal {exc.signum}"
                )
                records[item["id"]] = result_of(item, "NOT_REACHED", why, None, 0)
        write_out(out, records, previous + now() - started)
        print(f"review_mutate: interrupted by signal {exc.signum}", file=sys.stderr)
        return 128 + exc.signum
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)
    print(summary(records, previous + now() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
