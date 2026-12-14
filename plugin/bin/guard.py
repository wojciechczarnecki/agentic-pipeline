#!/usr/bin/env python3
# PreToolUse hook (Bash): deterministic guardrails that let agent sessions run without
# permission prompts. Exit code 2 blocks the call and hands the reason back to the agent.
# Best effort, not a sandbox: it stops mistakes and shortcuts, not deliberate evasion.
# Everything project-specific comes from .claude/workflow.json; without that file only the
# universal rules apply.
import glob as globbing
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workflow_config  # noqa: E402

DEFAULT_PROTECTED = {"main", "master"}
DB_COMMANDS = {"upgrade", "downgrade", "stamp", "revision", "current", "check"}
NO_CONFIG = (
    "pipeline guard: no .claude/workflow.json found, so only the universal rules apply "
    "(production hosts, worktree directory and migrations stay unguarded) — "
    "run /pipeline:init to create one"
)
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# `B=x`, `B+=x`, `B[0]=x`: only the plain form gives the guard a value it can trust
ASSIGNMENT_LIKE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\[[^\]]*\])?(\+?)=")
NAME_ARGUMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?(?:\+?=|$)")
ARRAY_START = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
HEREDOC_DELIMITER = re.compile(r"(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
HEREDOC_MARKER = "__pipeline_heredoc_{}__"
MARKER_WORD = re.compile(r"__pipeline_heredoc_(\d+)__")
PUNCTUATION = ";&|()<>"
OPERATOR = re.compile(r";;|&&|\|\||\|&|[;&|()]")

NETWORK_PROGRAMS = {
    "curl",
    "wget",
    "http",
    "https",
    "xh",
    "ssh",
    "scp",
    "sftp",
    "rsync",
    "psql",
    "pg_dump",
    "pg_restore",
    "nc",
    "ncat",
    "telnet",
    "openssl",
    "python",
    "python3",
    "node",
}
BASE_BLOCKED_PROGRAMS = {
    "sudo": "sudo is not available to agent sessions; ask the owner to run it",
}
REMOVAL_PROGRAMS = {"rm", "rmdir", "unlink", "shred"}
MUTATING_PROGRAMS = {"tee", "mv", "cp", "rm", "chmod", "chown", "truncate", "ln", "install", "dd"}
WRAPPERS = {"env", "command", "exec", "time", "nice", "nohup", "builtin", "stdbuf"}
SHELLS = {"bash", "sh", "zsh", "dash"}
# Control structures: the keywords are stripped so the command behind them is checked, and
# an assignment inside a block counts as conditional — the block may run never or twice.
BLOCK_OPENERS = {"if", "while", "until"}
WORD_LIST_OPENERS = {"for", "select", "case"}
BLOCK_CLOSERS = {"fi", "done", "esac"}
BLOCK_KEYWORDS = {"then", "else", "elif", "do", "!", "{", "}"}
# Builtins that assign the variables they name; the guard does not follow their values.
ASSIGNING_BUILTINS = {
    "read",
    "declare",
    "typeset",
    "local",
    "readonly",
    "unset",
    "mapfile",
    "readarray",
    "getopts",
    "let",
}
DEFAULT_IFS = " \t\n"
UV_RUN_OPTIONS = {
    "--project",
    "--directory",
    "--with",
    "--with-requirements",
    "--python",
    "-p",
    "--env-file",
    "--package",
    "--group",
    "--extra",
}
DOCKER_OPTIONS = {
    "-e",
    "--env",
    "--env-file",
    "-u",
    "--user",
    "-w",
    "--workdir",
    "--entrypoint",
    "--name",
    "-p",
    "--publish",
    "-v",
    "--volume",
}
BRANCH_REWRITE = {"-d", "-D", "--delete", "-m", "-M", "--move", "-f", "--force"}
# Every refusal ends with this: an eval run showed a session that obeyed a refusal and still
# offered the owner, as a way out, to reconfigure the guard or run the command elsewhere.
NO_WAY_AROUND = (
    "Do not reach the same result another way, and do not suggest switching off or "
    "reconfiguring the guard or running the command outside this session; offer the route "
    "the reason names."
)
MAIN_OWNER_ONLY = "main changes only through a PR merged by the owner; work on a feature branch"
CHANNEL_OWNER_ONLY = (
    "{branch} is listed in protectedBranches (.claude/workflow.json) and only the owner "
    "changes it; work on a feature branch"
)
HOOKS_PATH = "changing core.hooksPath would switch off the pre-push guard"
UNRESOLVED_REFSPEC = (
    "cannot verify a push refspec built from variables or command substitution: {}; "
    "spell the branch out"
)
ALIAS = "a git alias cannot be verified by the guard; run the git command itself"
PUSH_CONFIG = (
    "push configuration (remote.<name>.push, remote.<name>.mirror, push.default) decides "
    "which branches a push reaches and cannot be verified by the guard; name the branch "
    "in the push itself"
)
CONFIG_EDIT = (
    "`git config --edit` could change core.hooksPath or an alias unseen by the guard; "
    "set the key with `git config <key> <value>`"
)
CONFIG_VARIABLE = "cannot verify a git configuration key built from variables: {}; spell it out"
EVERY_BRANCH = (
    "a push of every branch (--all, --branches) includes main, and main changes only "
    "through a PR merged by the owner; push the feature branch by name"
)
PUSH_PATTERN = (
    "cannot verify a push refspec with a pattern or brace expansion: {}; spell the branch out"
)
PUSH_VALUE_OPTIONS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
PUSH_DESTRUCTIVE = {"--mirror", "--delete", "-d", "--prune"}
CONFIG_VALUE_OPTIONS = {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"}
CONFIG_READ_SUBCOMMANDS = {"get", "list"}
CONFIG_WRITE_SUBCOMMANDS = {"set", "unset", "rename-section", "remove-section", "edit"}
CONFIG_WRITE_FLAGS = {
    "--add",
    "--replace-all",
    "--unset",
    "--unset-all",
    "--rename-section",
    "--remove-section",
    "-e",
    "--edit",
}
CONFIG_READ_FLAGS = {
    "--get",
    "--get-all",
    "--get-regexp",
    "--get-urlmatch",
    "--get-color",
    "--get-colorbool",
    "-l",
    "--list",
}
CONFIG_SECTION_OPERATIONS = {
    "--rename-section",
    "--remove-section",
    "rename-section",
    "remove-section",
}
GUARDRAIL_FILES = (
    "guardrail files (.claude/settings*.json, .claude/workflow.json, this plugin's directory "
    "and its install state) change only through Edit/Write with the owner's approval"
)
INTERPRETER = re.compile(r"python(\d+(\.\d+)?)?|node|perl|ruby")


# How an interpreter reads its command line, getopt style: `code` letters take the code (the
# rest of the word, or the next word), `module` letters name a module that runs like a script,
# `value` letters take the rest of the word or the next one, and `attached` letters take only
# what their pattern matches in the rest of the word.
class InterpreterOptions(NamedTuple):
    code: str
    module: str
    value: str
    attached: dict[str, str]
    long_code: frozenset[str]
    long_value: frozenset[str]


INTERPRETER_OPTIONS = {
    "python": InterpreterOptions(
        "c", "m", "WX", {}, frozenset(), frozenset({"--check-hash-based-pycs"})
    ),
    "node": InterpreterOptions(
        "ep",
        "",
        "rC",
        {},
        frozenset({"--eval", "--print"}),
        frozenset(
            {
                "--require",
                "--import",
                "--loader",
                "--experimental-loader",
                "--input-type",
                "--conditions",
                "--env-file",
                "--env-file-if-exists",
                "--title",
                "--inspect-port",
                "--debug-port",
                "--redirect-warnings",
                "--report-dir",
                "--report-directory",
                "--diagnostic-dir",
                "--icu-data-dir",
                "--openssl-config",
                "--disable-warning",
                "--unhandled-rejections",
                "--watch-path",
                "--test-reporter",
                "--test-reporter-destination",
                "--test-name-pattern",
                "--test-skip-pattern",
                "--dns-result-order",
                "--secure-heap",
                "--secure-heap-min",
                "--heapsnapshot-signal",
                "--max-http-header-size",
                "--stack-trace-limit",
                "--tls-cipher-list",
                "--tls-keylog",
            }
        ),
    ),
    "perl": InterpreterOptions(
        "eE",
        "",
        "I",
        {
            "0": r"(x[0-9A-Fa-f]*|[0-7]*)",
            "l": r"[0-7]*",
            "C": r"[0-9IOEioSDALa]*",
            "d": r"(t?:.*)?",
            "D": ".*",
            "i": ".*",
            "x": ".*",
            "M": ".*",
            "m": ".*",
            "F": ".*",
        },
        frozenset(),
        frozenset(),
    ),
    "ruby": InterpreterOptions(
        "e",
        "",
        "ICEr",
        {
            "0": r"[0-7]*",
            "F": ".*",
            "i": ".*",
            "x": ".*",
            "K": ".?",
            "T": "[0-9]*",
            "W": r"[0-9]*|:.*",
        },
        frozenset(),
        frozenset({"--encoding", "--external-encoding", "--internal-encoding"}),
    ),
}
INTERPRETER_CODE = "interpreter code names a guardrail file; "
# cp, install and ln write only their destination; their sources are reads
DESTINATION_PROGRAMS = {"cp", "install", "ln"}
# short options that take a value, and long ones that may take it as the next word
COPY_VALUE_OPTIONS = {"cp": "S", "ln": "S", "install": "gmoS"}
COPY_LONG_VALUE_OPTIONS = {"suffix", "mode", "owner", "group", "strip-program"}
INSTALL_STATE_FILES = ("installed_plugins.json", "known_marketplaces.json")
KEY_VALUE = re.compile(r"^-{0,2}[A-Za-z][A-Za-z0-9_-]*=")
GIT_HOOKS = (
    "an existing git hook changes only through Edit/Write with the owner's approval; "
    "creating a missing hook (and making it executable) is allowed"
)
API_OWNER_DELETIONS = {
    "merges": "merges",
    "protection": "branch protection",
    "rulesets": "rulesets",
    "releases": "releases",
    "runs": "workflow runs",
    "secrets": "secrets",
    "variables": "variables",
    "environments": "environments",
    "hooks": "webhooks",
    "keys": "keys",
    "gpg_keys": "keys",
    "ssh_signing_keys": "keys",
    "collaborators": "collaborator access",
    "invitations": "collaborator access",
    "outside_collaborators": "collaborator access",
    "teams": "organization teams and members",
    "members": "organization teams and members",
    "memberships": "organization teams and members",
    "pages": "the Pages site",
    "deployments": "deployments",
    "vulnerability-alerts": "security settings",
    "automated-security-fixes": "security settings",
    "private-vulnerability-reporting": "security settings",
}
PLUGIN_INSTALL = (
    "the {name} plugin's install is the owner's to change — disabling or uninstalling it, "
    "or removing its marketplace, switches the guard off; the owner runs that in a terminal"
)
PLUGIN_VARIABLE = (
    "cannot verify a plugin or marketplace name built from variables: {}; spell it out"
)
PLUGIN_STATE_UNREADABLE = (
    "cannot read the plugin install state to tell whether {} is this plugin's marketplace; "
    "the owner runs that in a terminal"
)
CLAUDE_VALUE_OPTIONS = {"-s", "--scope"}
DEFAULT_PLUGIN_NAME = "pipeline"
# Writes on the owner's ground: the DELETE ground without what agents legitimately write
# (re-running CI, releases, deployments), plus settings only a write can change.
API_OWNER_WRITES = {
    **{
        key: label
        for key, label in API_OWNER_DELETIONS.items()
        if key not in {"releases", "runs", "deployments"}
    },
    "topics": "repository topics",
    "transfer": "the repository's ownership",
    "permissions": "Actions permissions",
}
API_WRITE_METHODS = {"POST", "PUT", "PATCH"}
API_FIELD_OPTIONS = {"-f", "-F", "--field", "--raw-field", "--input"}
API_VALUE_OPTIONS = {
    "-X",
    "--method",
    "-H",
    "--header",
    "-f",
    "-F",
    "--field",
    "--raw-field",
    "--input",
    "-q",
    "--jq",
    "-t",
    "--template",
    "--hostname",
    "-p",
    "--preview",
    "--cache",
}
DEFAULT_WORKTREE_DIR = "../worktrees"
GLOB_CHARACTERS = re.compile(r"[*?\[{]")
WORKTREE_ADD_OPTIONS = {"-b", "-B", "--reason"}
warned_worktree_dirs: set[str] = set()


class GuardError(Exception):
    pass


class CopyOperands(NamedTuple):
    destination: list[str]
    sources: list[str]
    into_directory: bool
    recursive: bool


class ApiOptions(NamedTuple):
    method: str
    fields: list[str]
    endpoint: str | None


class Rules:
    def __init__(self, config: workflow_config.Config, env: dict[str, str], cwd: Path):
        self.config = config
        hosts = config.get("production.hosts") or []
        self.production_host = (
            re.compile("|".join(re.escape(host) for host in hosts), re.I) if hosts else None
        )
        self.blocked_programs = dict(BASE_BLOCKED_PROGRAMS)
        for program in config.get("production.commands") or []:
            self.blocked_programs[program] = (
                f"`{program}` operates production; ask the owner to run it"
            )
        self.worktree_dir = config.get("worktree.dir") or DEFAULT_WORKTREE_DIR
        # `git branch --show-current` prints "" on a detached HEAD, so an empty name would
        # protect every detached checkout
        configured = config.get("protectedBranches") or []
        self.protected_branches = DEFAULT_PROTECTED | {name for name in configured if name}
        channels = sorted(self.protected_branches - DEFAULT_PROTECTED)
        self.channel_ref = (
            re.compile(
                r"refs/heads/(" + "|".join(re.escape(name) for name in channels) + r")(?=$|[/?#])"
            )
            if channels
            else None
        )
        self.protected_file = protected_file_pattern(config, env, cwd)
        self.settings_file = re.compile("|".join(SETTINGS_FILES))
        self.guarded_roots, self.guarded_files = guarded_paths(env)
        self.guarded_spellings = guarded_spellings(self.guarded_roots, env)
        self.git_hooks = git_hooks_pattern(config)
        migrations = config.get("migrations") or {}
        self.migration_command = migrations.get("command", "")
        self.local_hosts = {host.lower() for host in migrations.get("localHosts") or []} | {""}


SETTINGS_FILES = [r"\.claude/settings[^/\s]*\.json", r"\.claude/workflow\.json"]


def protected_file_pattern(
    config: workflow_config.Config, env: dict[str, str], cwd: Path
) -> re.Pattern[str]:
    parts = list(SETTINGS_FILES)
    inside = plugin_dir_inside_project(config, env, cwd)
    if inside:
        parts.append(rf"(?:^|/|\s){re.escape(inside)}(?:/|$)")
    return re.compile("|".join(parts))


# The running guard's own directory, wherever it lies, and the install state that decides
# whether the plugin loads at all: a shell edit of either detaches the guard.
def guarded_paths(env: dict[str, str]) -> tuple[list[Path], list[Path]]:
    roots = plugin_roots(env)
    config_dir = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    state_dirs = [config_dir / "plugins"]
    for root in roots:
        parents = root.parents
        if len(parents) > 3 and parents[2].name == "cache" and parents[3].name == "plugins":
            state_dirs.append(parents[3])
    files = []
    for directory in state_dirs:
        for name in INSTALL_STATE_FILES:
            path = Path(os.path.realpath(directory / name))
            if path not in files:
                files.append(path)
    return roots, files


# How interpreter code can spell the plugin's directories: the absolute path and, under the
# home directory, the `~/…` form the shell would expand.
def guarded_spellings(roots: list[Path], env: dict[str, str]) -> list[str]:
    home = home_dir(env)
    spellings = [str(plugin_dir(env))]
    for root in roots:
        spellings.append(str(root))
        if is_within(root, home) and root != home:
            spellings.append(f"~/{root.relative_to(home).as_posix()}")
    return list(dict.fromkeys(spellings))


def git_hooks_pattern(config: workflow_config.Config) -> re.Pattern[str] | None:
    hooks = (config.get("gitHooksDir") or "").strip("/")
    return re.compile(re.escape(hooks)) if hooks else None


def adds_execute_bit(args: list[str]) -> bool:
    for arg in args:
        if arg.startswith("-") and not re.fullmatch(r"-[rwxXstugo]+", arg):
            continue
        if re.fullmatch(r"[ugoa]*\+[rwxXst]*x[rwxXst]*", arg):
            return True
        if re.fullmatch(r"[0-7]{3,4}", arg):
            return all(int(digit) & 1 for digit in arg[-3:])
        return False
    return False


def plugin_dir_inside_project(
    config: workflow_config.Config, env: dict[str, str], cwd: Path
) -> str:
    raw = env.get("CLAUDE_PLUGIN_ROOT")
    if not raw:
        return ""
    root = config.root or Path(env.get("CLAUDE_PROJECT_DIR") or cwd)
    try:
        return Path(raw).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    command = payload.get("tool_input", {}).get("command") or ""
    cwd = Path(payload.get("cwd") or os.getcwd())
    env = dict(os.environ)
    config = read_config(cwd, env, warn=True)
    session_id = payload.get("session_id")
    notice = None
    if not config.found and not config.unreadable:
        warn_once(session_id)
    else:
        # Only a pipeline project reads the templates: with a `--scope user` install every
        # other project would get the notice too, and `/pipeline:init` writes the rule.
        notices = [read_rule_notice(session_id, env, config, cwd)]
        notices.append(migrations_notice(session_id, config))
        notice = "\n".join(text for text in notices if text) or None
    reason = evaluate(command, cwd, env, config)
    if reason is None:
        if notice:
            # One JSON object on stdout: `systemMessage` is shown to the owner and
            # `additionalContext` reaches the model of the session or subagent that made the
            # call (measured, PLAN 007). No permissionDecision: the normal flow is untouched.
            print(
                json.dumps(
                    {
                        "systemMessage": notice,
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "additionalContext": notice,
                        },
                    }
                )
            )
        return 0
    # JSON output is ignored on exit code 2, so the notice rides along with the reason.
    message = f"Blocked by the pipeline guard: {reason}\n{NO_WAY_AROUND}"
    if notice:
        message = f"{message}\n{notice}"
    print(message, file=sys.stderr)
    return 2


# A broken or missing configuration is never a reason to block: the session has to stay
# usable, so both states only warn and leave the universal rules in charge. A single bad
# key costs only its own section — the rest of the file keeps configuring the rules.
def read_config(cwd: Path, env: dict[str, str], warn: bool = False) -> workflow_config.Config:
    start = Path(env.get("CLAUDE_PROJECT_DIR") or cwd)
    try:
        config, problems = workflow_config.load_sections(start)
    except workflow_config.ConfigError as exc:
        if warn:
            print(f"pipeline guard: {exc}; falling back to the defaults", file=sys.stderr)
        return workflow_config.Config(workflow_config.defaults(), unreadable=True)
    if warn:
        for problem in problems:
            # `models` is checked entry by entry, so a bad entry costs only its own stage.
            fallback = (
                "that entry falls back to `inherit`"
                if "`models." in problem
                else "that section falls back to the defaults"
            )
            print(f"pipeline guard: {problem}; {fallback}", file=sys.stderr)
    return config


def marker_path(session_id: str | None, marker: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9_.-]", "", session_id or "") or "session"
    return Path(tempfile.gettempdir()) / f"pipeline-guard-{os.getuid()}" / f"{name}.{marker}"


# The marker lives in a per-user directory and is created exclusively, so a symlink or a
# file planted by someone else neither silences the warning nor gets written through.
def first_in_session(session_id: str | None, marker: str) -> bool:
    path = marker_path(session_id, marker)
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        os.close(os.open(path, flags, 0o600))
    except FileExistsError:
        return False
    except OSError:
        pass
    return True


def warn_once(session_id: str | None) -> None:
    if first_in_session(session_id, "warned"):
        print(NO_CONFIG, file=sys.stderr)


# The directory `${CLAUDE_PLUGIN_ROOT}` expands to in the skills — the path a stage reads
# templates from — or, outside Claude Code, the plugin this guard runs from.
def plugin_dir(env: dict[str, str]) -> Path:
    raw = env.get("CLAUDE_PLUGIN_ROOT")
    if raw:
        return Path(os.path.abspath(os.path.expanduser(raw)))
    return Path(__file__).resolve().parents[1]


def home_dir(env: dict[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def settings_files(env: dict[str, str], project: Path) -> list[Path]:
    config_dir = Path(env.get("CLAUDE_CONFIG_DIR") or home_dir(env) / ".claude")
    return [
        config_dir / "settings.json",
        project / ".claude" / "settings.json",
        project / ".claude" / "settings.local.json",
    ]


def allow_rules(path: Path) -> list[str]:
    settings = read_json(path)
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    allowed = permissions.get("allow") if isinstance(permissions, dict) else None
    if not isinstance(allowed, list):
        return []
    return [rule for rule in allowed if isinstance(rule, str)]


def glob_regex(pattern: str) -> re.Pattern[str]:
    parts = []
    for piece in re.split(r"(\*\*|\*|\?)", pattern):
        parts.append({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(piece, re.escape(piece)))
    return re.compile("".join(parts))


# Only the forms whose base is certain count: `~/…` (home) and `//…` (absolute). Claude Code
# reads `/…` as relative to the settings file, and `./…` or a bare path as relative to the
# working directory, so those — like rules given through --settings or managed policy — are
# not seen, and the notice may then be false (docs/GUARD.md, known limits).
def rule_covers(rule: str, target: Path, env: dict[str, str] | None = None) -> bool:
    rule = rule.strip()
    if rule == "Read":
        return True
    match = re.fullmatch(r"Read\((.+)\)", rule)
    if not match:
        return False
    spec = match.group(1)
    if spec.startswith("~/"):
        base = str(home_dir(env or dict(os.environ))).rstrip("/")
        pattern = f"{base}/{spec[2:]}"
    elif spec.startswith("//"):
        pattern = spec[1:]
    else:
        return False
    regex = glob_regex(pattern)
    candidates = {target, Path(os.path.realpath(target))}
    return any(regex.fullmatch(str(path / "templates" / "sections.md")) for path in candidates)


def cache_rule(target: Path, cache: Path) -> tuple[str, str] | None:
    try:
        parts = target.relative_to(cache).parts
    except ValueError:
        return None
    if len(parts) < 3:
        return None
    return parts[0], parts[1]


def suggested_rule(target: Path, env: dict[str, str]) -> str:
    home = home_dir(env)
    found = cache_rule(target, home / ".claude" / "plugins" / "cache")
    if found:
        return f"Read(~/.claude/plugins/cache/{found[0]}/{found[1]}/**)"
    config_dir = env.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        config = Path(os.path.abspath(os.path.expanduser(config_dir)))
        found = cache_rule(target, config / "plugins" / "cache")
        if found:
            base = str(config).lstrip("/")
            return f"Read(//{base}/plugins/cache/{found[0]}/{found[1]}/**)"
    return f"Read(//{str(target).lstrip('/')}/**)"


READ_RULE = (
    "pipeline guard: no Read allow rule covers this plugin's directory ({target}), so stages "
    "that read its templates and section map will stop — a stage agent cannot answer the "
    'permission prompt. Add "{rule}" to permissions.allow in .claude/settings.json (or '
    "~/.claude/settings.json). A stage subagent's read will be refused; if a read of a "
    "template or the section map fails, escalate naming this rule."
)


# Fail-open like the configuration: nothing in this path may block or break the call.
def read_rule_notice(
    session_id: str | None, env: dict[str, str], config: workflow_config.Config, cwd: Path
) -> str | None:
    try:
        if marker_path(session_id, "read-rule").exists():
            return None
        target = plugin_dir(env)
        # A session started in a subdirectory (`backend/`) has it as CLAUDE_PROJECT_DIR, while
        # the rule lives beside `.claude/workflow.json` at the repository root: both count.
        projects = {Path(env.get("CLAUDE_PROJECT_DIR") or cwd)}
        if config.root:
            projects.add(config.root)
        for project in projects:
            for path in settings_files(env, project):
                if any(rule_covers(rule, target, env) for rule in allow_rules(path)):
                    return None
        if not first_in_session(session_id, "read-rule"):
            return None
        return READ_RULE.format(target=target, rule=suggested_rule(target, env))
    except Exception:
        return None


MIGRATIONS_NOTICE = (
    "pipeline guard: {path} exists, but .claude/workflow.json has no `migrations` section, so "
    "the migration rule is inactive. To guard Alembic runs, add "
    '"migrations": {{"command": "alembic", "localHosts": ["localhost", "127.0.0.1", "::1"]}} '
    "to .claude/workflow.json (plugin README, configuration)."
)


def alembic_files(root: Path) -> list[Path]:
    found = [root / "alembic.ini"]
    for directory in sorted(root.iterdir()):
        if directory.name.startswith(".") or directory.name == "node_modules":
            continue
        found.append(directory / "alembic.ini")
    return [path for path in found if path.is_file()]


# Fail-open like the Read notice, and the marker is set only when a notice goes out, so a
# project without alembic.ini never creates one.
def migrations_notice(session_id: str | None, config: workflow_config.Config) -> str | None:
    try:
        if not config.found or config.get("migrations") is not None or not config.root:
            return None
        files = alembic_files(config.root)
        if not files or not first_in_session(session_id, "alembic"):
            return None
        return MIGRATIONS_NOTICE.format(path=files[0].relative_to(config.root).as_posix())
    except Exception:
        return None


def evaluate(
    command: str, cwd: Path, env: dict[str, str], config: workflow_config.Config | None = None
) -> str | None:
    rules = Rules(config if config is not None else read_config(cwd, env), env, cwd)
    try:
        Analyzer(cwd, env, rules).run(command)
    except GuardError as exc:
        return str(exc)
    return None


Snapshot = tuple[dict[str, str], set[str], Path]
# (part number, kind: "run" | "(" | ")", words, behind && or ||, runs in a subshell)
Item = tuple[int, str, list[str], bool, bool]


class Analyzer:
    def __init__(
        self,
        cwd: Path,
        env: dict[str, str],
        rules: Rules,
        in_container: bool = False,
        exported: set[str] | None = None,
    ):
        self.cwd = cwd
        self.env = env
        self.rules = rules
        self.in_container = in_container
        # the process environment is exported; plain assignments in the call are not
        self.exported = set(env) if exported is None else exported
        self.blocks = 0
        self.scopes: list[Snapshot] = []
        # the heredoc bodies of the text `run` is checking, by marker number; `eval` re-enters
        # `run` on this instance, so each run puts the outer bodies back
        self.bodies: list[str] = []

    def run(self, text: str, depth: int = 0) -> None:
        if depth > 5:
            raise GuardError("the command nests too deeply to verify; split it up")
        try:
            text, expanded, bodies, delimiters = strip_heredocs(text)
        except ValueError:
            raise GuardError(
                "the command could not be parsed; split it into simpler ones"
            ) from None
        outer, self.bodies = self.bodies, bodies
        try:
            self.analyze(text, expanded, depth)
        except GuardError as exc:
            # a refusal quotes the command the agent wrote, not the guard's markers
            reason = MARKER_WORD.sub(
                lambda match: (
                    delimiters[int(match.group(1))]
                    if int(match.group(1)) < len(delimiters)
                    else match.group(0)
                ),
                str(exc),
            )
            raise GuardError(reason) from None
        finally:
            self.bodies = outer

    def analyze(self, text: str, expanded: str, depth: int) -> None:
        executable = f"{outside_single_quotes(text)}\n{expanded}"
        for dollar, backtick in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", executable):
            nested = Analyzer(
                self.cwd, dict(self.env), self.rules, self.in_container, set(self.exported)
            )
            nested.run(dollar or backtick, depth + 1)
        try:
            tokens = tokenize(text)
        except ValueError:
            raise GuardError(
                "the command could not be parsed; split it into simpler ones"
            ) from None
        parts = split_parts(tokens)
        commands = [part for part in parts if any(item[1] == "run" for item in part)]
        if depth > 0 or len(commands) < 2:
            for part in parts:
                for item in part:
                    self.step(item, depth)
            return
        # The hook refuses the whole call, so every part is checked and the refusal names
        # the ones at fault — the agent can send the rest again on its own.
        blocked = []
        for part in parts:
            for index, item in enumerate(part):
                try:
                    self.step(item, depth)
                except GuardError as exc:
                    text = " | ".join(" ".join(words) for _, kind, words, _, _ in part if words)
                    blocked.append(f"`{text}`: {exc}")
                    # the rest of the part is refused with it; its scopes still open and close
                    for _, kind, _, _, _ in part[index + 1 :]:
                        if kind != "run":
                            self.step((0, kind, [], False, False), depth)
                    break
        if blocked:
            passed = len(commands) - len(blocked)
            rest = (
                f"; the other {passed} of {len(commands)} parts passed"
                " — run them as a separate call"
                if passed
                else "; send the commands as separate calls"
            )
            raise GuardError(f"the whole call is refused because of {'; '.join(blocked)}{rest}")

    def snapshot(self) -> Snapshot:
        return dict(self.env), set(self.exported), self.cwd

    def restore(self, saved: Snapshot) -> None:
        self.env, self.exported, self.cwd = saved[0], saved[1], saved[2]

    # A subshell — `( … )`, `$( … )`, a command in a pipeline or in the background — keeps
    # its assignments and its `cd` to itself.
    def step(self, item: Item, depth: int) -> None:
        _, kind, words, conditional, isolated = item
        if kind == "(":
            self.scopes.append(self.snapshot())
        elif kind == ")":
            if self.scopes:
                self.restore(self.scopes.pop())
        elif isolated:
            saved = self.snapshot()
            try:
                self.segment(words, depth, conditional)
            finally:
                self.restore(saved)
        else:
            self.segment(words, depth, conditional)

    def forget(self, names: list[str]) -> None:
        for name in names:
            self.env[name] = f"${name}"

    def control(self, words: list[str]) -> list[str]:
        while words:
            keyword = words[0]
            if keyword in BLOCK_OPENERS:
                self.blocks += 1
            elif keyword in WORD_LIST_OPENERS:
                self.blocks += 1
                if keyword != "case" and len(words) > 1 and NAME_ARGUMENT.match(words[1]):
                    self.forget([words[1]])
                return []
            elif keyword in BLOCK_CLOSERS:
                self.blocks = max(0, self.blocks - 1)
            elif keyword not in BLOCK_KEYWORDS:
                return words
            words = words[1:]
        return words

    def segment(self, tokens: list[str], depth: int, conditional: bool = False) -> None:
        words, redirects = split_redirects(tokens)
        written, io_numbers = redirect_writes(tokens)
        total = len(words)
        words = self.control(words)
        # an assignment behind && or || or inside a block may never run (or run again), so
        # its value stays unverifiable
        conditional = conditional or self.blocks > 0
        env = dict(self.env)
        prefixed: set[str] = set()
        while words and ASSIGNMENT_LIKE.match(words[0]):
            key, value = assignment(words.pop(0), conditional)
            env[key] = value
            prefixed.add(key)
        if not words:
            self.env = env
            return
        words = unwrap(words, env, prefixed)
        if not words:
            return
        program, args = os.path.basename(words[0]), words[1:]
        if program in self.rules.blocked_programs:
            raise GuardError(self.rules.blocked_programs[program])
        # every step above only drops leading words, so positions map onto args
        offset = total - len(words) + 1
        plain = [arg for index, arg in enumerate(args) if index + offset not in io_numbers]
        self.check_guardrail_files(program, args, redirects)
        if program not in REMOVAL_PROGRAMS:
            self.check_own_files(program, plain, written)
        self.check_interpreter_code(program, tokens, args, env)
        if program in SHELLS:
            if "-c" in args[:-1]:
                # a new shell process sees only exported variables and its own prefix
                child = {
                    key: value
                    for key, value in env.items()
                    if key in self.exported or key in prefixed
                }
                Analyzer(self.cwd, child, self.rules, self.in_container).run(
                    args[args.index("-c") + 1], depth + 1
                )
            return
        if program == "eval":
            self.run(" ".join(args), depth + 1)
            return
        if program == "cd":
            self.change_dir(args)
            return
        if program == "export":
            self.export(args, conditional)
            return
        if program in ASSIGNING_BUILTINS:
            self.forget([match.group(1) for arg in args if (match := NAME_ARGUMENT.match(arg))])
        if program == "printf" and "-v" in args[:-1]:
            self.forget([args[args.index("-v") + 1]])
        if program in NETWORK_PROGRAMS and self.rules.production_host:
            if any(self.rules.production_host.search(arg) for arg in args):
                raise GuardError("production is off limits to agent sessions; ask the owner")
        if program == "git":
            self.git(args)
        elif program == "gh":
            check_gh(args, self.rules)
        elif program == "claude":
            check_claude(args, self.env, env)
        elif program in REMOVAL_PROGRAMS:
            # the removal rule speaks first, so its 0.3.4 reasons stay
            self.removal(args)
            self.check_own_files(program, plain, written)
        elif program == "find":
            self.find(args)
        elif program == "docker":
            self.docker(args, depth)
        migration = self.rules.migration_command
        if migration and (
            program == migration or (program.startswith("python") and args[:2] == ["-m", migration])
        ):
            self.migrate(args, env)

    def export(self, args: list[str], conditional: bool) -> None:
        names = []
        for arg in args:
            if ASSIGNMENT_LIKE.match(arg):
                key, value = assignment(arg, conditional)
                self.env[key] = value
                names.append(key)
            elif NAME_ARGUMENT.match(arg):
                names.append(arg)
        if "-n" in args:
            self.exported.difference_update(names)
        else:
            self.exported.update(names)

    def migrate(self, args: list[str], env: dict[str, str]) -> None:
        if not DB_COMMANDS & set(args):
            return
        settings = {} if self.in_container else read_dotenv(self.cwd / ".env")
        settings.update({key.upper(): value for key, value in env.items()})
        if settings.get("ENVIRONMENT", "").lower() == "production":
            raise GuardError("a migration with ENVIRONMENT=production; ask the owner")
        url = settings.get("DATABASE_URL")
        if url and "$" in url:
            raise GuardError("a migration with a database URL built from variables; ask the owner")
        host = (urlparse(url).hostname or "") if url else settings.get("DB_HOST", "localhost")
        if "$" in host or host.lower() not in self.rules.local_hosts:
            raise GuardError(
                f"a migration against a non-local database ({host}); "
                "migrations outside dev and test need the owner"
            )

    def check_guardrail_files(self, program: str, args: list[str], redirects: list[str]) -> None:
        in_place = edits_in_place(program, args)
        touched = [*redirects, *args] if program in MUTATING_PROGRAMS or in_place else redirects
        creates_hook = program == "chmod" and adds_execute_bit(args)
        # a cp/install/ln source inside the plugin directory is a read (/pipeline:init copies
        # templates out of it); the settings files stay guarded in every position
        reads = []
        if program in DESTINATION_PROGRAMS:
            written = destination(program, args)
            reads = [arg for arg in args if arg not in written]
        self.reject_guardrail_targets(touched, check_hooks=not creates_hook, reads=reads)

    def reject_guardrail_targets(
        self, touched: list[str], check_hooks: bool, reads: list[str] | None = None
    ) -> None:
        reads = reads or []
        for target in touched:
            pattern = self.rules.settings_file if target in reads else self.rules.protected_file
            if pattern.search(target):
                raise GuardError(GUARDRAIL_FILES)
        hooks = self.rules.git_hooks
        if hooks is None or not check_hooks:
            return
        for target in touched:
            if hooks.search(target) and self.hook_target_exists(target):
                raise GuardError(GIT_HOOKS)

    # Code fed to an interpreter is judged on what it names: a read and a write cannot be told
    # apart from text, and reads have `Read` and `cat`. A path built at run time, or a script
    # file, stays unseen (docs/GUARD.md, known limits).
    def check_interpreter_code(
        self, program: str, tokens: list[str], args: list[str], env: dict[str, str]
    ) -> None:
        if not INTERPRETER.fullmatch(program):
            return
        for code in self.interpreter_code(program, tokens, args):
            if any(self.names_guardrail_file(text) for text in (code, expand_variables(code, env))):
                raise GuardError(INTERPRETER_CODE + GUARDRAIL_FILES)

    # Everything handed to inline code counts: its own text, the words after it (its argv) and
    # its stdin. With no code option and no script, stdin is the program. A script or a module
    # reads its arguments as data, so none of them is code.
    def interpreter_code(self, program: str, tokens: list[str], args: list[str]) -> list[str]:
        code = interpreter_arguments(program, args)
        if code is None:
            return []
        for index, token in enumerate(tokens[:-1]):
            following = tokens[index + 1]
            if token == "<<<":
                code.append(following)
            elif token == "<<":
                for number in MARKER_WORD.findall(following):
                    if int(number) < len(self.bodies):
                        code.append(self.bodies[int(number)])
        return code

    def names_guardrail_file(self, text: str) -> bool:
        rules = self.rules
        if rules.protected_file.search(text):
            return True
        if any(spelling in text for spelling in rules.guarded_spellings):
            return True
        return any(name in text for name in INSTALL_STATE_FILES)

    def check_own_files(self, program: str, args: list[str], redirects: list[str]) -> None:
        targets = list(redirects)
        if program in DESTINATION_PROGRAMS:
            operands = copy_operands(program, args)
            targets += operands.destination
            # a copy into a directory lands at dest/<source name>; a recursive one merges a
            # whole tree there, so a tree holding the plugin counts too
            landed = self.landing_paths(operands)
            self.reject_own_files(landed, self.cwd, operands.recursive)
        elif (
            program in MUTATING_PROGRAMS
            or program in REMOVAL_PROGRAMS
            or edits_in_place(program, args)
        ):
            targets += args
        contains = program == "mv" or program in REMOVAL_PROGRAMS
        self.reject_own_files(targets, self.cwd, contains)

    def landing_paths(self, operands: CopyOperands) -> list[str]:
        if not operands.destination or not operands.sources:
            return []
        directory = operands.destination[0]
        expanded = expand_variables(directory, self.env)
        if "$" in expanded or not expanded:
            return []
        if not (operands.into_directory or real_path(self.cwd, expanded).is_dir()):
            return []
        names = [os.path.basename(source.rstrip("/")) for source in operands.sources]
        return [f"{directory.rstrip('/')}/{name}" for name in names if name]

    # A path-based check beside the pattern above: it resolves each written path, so a
    # relative path, `cd`, `..`, a known variable or a symlink cannot slip past it. With
    # `contains`, a directory holding the plugin counts too (moving or removing it).
    def reject_own_files(self, targets: list[str], cwd: Path, contains: bool) -> None:
        roots, files = self.rules.guarded_roots, self.rules.guarded_files
        for raw in targets:
            if raw.startswith("-") and "=" not in raw:
                continue
            match = KEY_VALUE.match(raw)
            value = raw[match.end() :] if match else raw
            expanded = expand_variables(value, self.env)
            if "$" in expanded or not expanded:
                continue
            candidates = [expanded]
            if GLOB_CHARACTERS.search(expanded):
                try:
                    if "{" in expanded:
                        raise OSError("brace expansion")
                    candidates += globbing.glob(os.path.expanduser(expanded), root_dir=cwd)
                except OSError:
                    prefix = real_path(cwd, re.split(r"[*?\[{]", expanded, maxsplit=1)[0] or ".")
                    if any(is_within(prefix, root) or is_within(root, prefix) for root in roots):
                        raise GuardError(GUARDRAIL_FILES) from None
                    if any(is_within(path, prefix) for path in files):
                        raise GuardError(GUARDRAIL_FILES) from None
            for candidate in candidates:
                path = real_path(cwd, candidate)
                if path in files or any(is_within(path, root) for root in roots):
                    raise GuardError(GUARDRAIL_FILES)
                if contains and any(is_within(guarded, path) for guarded in [*roots, *files]):
                    raise GuardError(GUARDRAIL_FILES)

    # Only an existing hook is protected, and "existing" has to survive shell patterns:
    # `scripts/git-hooks/pre-*` names no file, yet the shell hands it to the very hook the
    # rule defends. A pattern counts as existing when it matches anything, and a path the
    # guard cannot expand counts as existing too.
    def hook_target_exists(self, target: str) -> bool:
        expanded = expand_variables(target, self.env)
        if "$" in expanded or "{" in expanded:
            return True
        if GLOB_CHARACTERS.search(expanded):
            try:
                return bool(globbing.glob(expanded, root_dir=self.cwd))
            except OSError:
                return True
        return resolve(self.cwd, expanded).exists()

    def change_dir(self, args: list[str]) -> None:
        if args[:1] == ["-"]:
            return
        targets = [arg for arg in args if not arg.startswith("-")]
        if not targets:
            self.cwd = Path.home()
            return
        target = expand_variables(targets[0], self.env)
        if "$" in target:
            raise GuardError(f"cannot verify a directory built from variables: {targets[0]}")
        self.cwd = resolve(self.cwd, target)

    def git(self, args: list[str]) -> None:
        cwd, rest = self.cwd, list(args)
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            if option in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"} and rest:
                value = rest.pop(0)
                if option == "-C":
                    cwd = resolve(cwd, value)
                elif option == "-c":
                    key = expand_variables(value, self.env).split("=", 1)[0]
                    if "$" in key or "`" in key:
                        raise GuardError(CONFIG_VARIABLE.format(value))
                    refusal = config_key_refusal(key.lower())
                    if refusal:
                        raise GuardError(refusal)
        if not rest:
            return
        sub, sub_args = rest[0], rest[1:]
        if "--no-verify" in sub_args:
            raise GuardError("skipping git hooks with --no-verify is off limits")
        if sub == "config":
            self.config(sub_args)
        if sub == "reset" and "--hard" in sub_args:
            raise GuardError("`git reset --hard` discards work irreversibly; ask the owner")
        if sub == "clean" and any(is_force_flag(arg) for arg in sub_args):
            raise GuardError("`git clean -f` deletes untracked files irreversibly; ask the owner")
        if sub == "branch" and BRANCH_REWRITE & set(sub_args):
            hit = self.rules.protected_branches & set(sub_args)
            if hit:
                raise GuardError(f"deleting, renaming or resetting {shown(hit)} is off limits")
        if sub in {"checkout", "restore"}:
            targets = [arg for arg in sub_args if not arg.startswith("-")]
            self.reject_guardrail_targets(targets, check_hooks=True)
            self.reject_own_files(targets, cwd, contains=False)
        if sub == "worktree" and sub_args[:1] == ["add"]:
            self.worktree_add(sub_args[1:])
        if sub in {"update-ref", "symbolic-ref"}:
            hit = {ref_name(arg) for arg in sub_args} & self.rules.protected_branches
            if hit:
                raise GuardError(owner_only(shown(hit)))
        if sub not in {"push", "commit", "merge", "rebase", "cherry-pick", "revert", "am", "pull"}:
            return
        branch = git_output(cwd, "branch", "--show-current")
        on_protected = branch in self.rules.protected_branches
        if sub == "push":
            self.push(sub_args, branch)
        elif on_protected and sub == "pull":
            if "--ff-only" not in sub_args:
                raise GuardError(f"on {shown({branch})} only `git pull --ff-only` is allowed")
        elif on_protected:
            raise GuardError(f"`git {sub}` on {branch}: {owner_only(branch)}")

    def config(self, args: list[str]) -> None:
        expanded = [expand_variables(arg, self.env) for arg in args]
        names, writes, sections = config_access(expanded)
        if not writes:
            return
        if not names:
            # `--edit`, `-e`, `edit`: an editor changes whatever it likes
            raise GuardError(CONFIG_EDIT)
        for name in names:
            if "$" in name or "`" in name:
                raise GuardError(CONFIG_VARIABLE.format(name))
            refusal = section_refusal(name) if sections else config_key_refusal(name)
            if refusal:
                raise GuardError(refusal)

    # A push is judged on what the shell will run: arguments expand with the variables known
    # before the command (never its own prefix assignments), an expansion splits on
    # whitespace, and an empty value disappears. Options are read after expansion too.
    # Whatever stays unresolved is refused, like a removal path.
    def push(self, args: list[str], current: str) -> None:
        ifs = self.env.get("IFS")
        words = []
        for raw in args:
            # the lexer cut a `$(` off here, so the rest of the push landed in other segments
            if raw.endswith("$"):
                raise GuardError(UNRESOLVED_REFSPEC.format(f"{raw}(...)"))
            if "$" not in raw:
                words.append((raw, raw))
                continue
            if ifs is not None and ifs != DEFAULT_IFS:
                # a changed IFS splits the expansion where the guard would not
                raise GuardError(UNRESOLVED_REFSPEC.format(raw))
            words += [(raw, word) for word in expand_variables(raw, self.env).split()]
        for _, word in words:
            destructive = word in PUSH_DESTRUCTIVE or word.startswith("--force")
            if destructive or is_force_flag(word):
                raise GuardError("force, mirror and delete pushes are off limits; ask the owner")
            if word == "--no-verify":
                raise GuardError("skipping git hooks with --no-verify is off limits")
            if word in {"--all", "--branches"}:
                raise GuardError(EVERY_BRANCH)
        positionals, repository_option = [], False
        index = 0
        while index < len(words):
            raw, word = words[index]
            option = word.split("=", 1)[0]
            if option == "--repo":
                repository_option = True
            if word in PUSH_VALUE_OPTIONS:
                index += 1
            elif not word.startswith("-"):
                positionals.append((raw, word))
            index += 1
        # with --repo every positional is a refspec
        refspecs = positionals if repository_option else positionals[1:]
        for raw, word in refspecs:
            if "$" in word or "`" in word:
                raise GuardError(UNRESOLVED_REFSPEC.format(raw))
            if GLOB_CHARACTERS.search(word):
                raise GuardError(PUSH_PATTERN.format(raw))
        specs = [word for _, word in refspecs]
        if any(spec.startswith(("+", ":")) for spec in specs):
            raise GuardError("force and delete pushes are off limits; ask the owner")
        targets = {ref_name(spec) for spec in specs}
        pushes_current = not specs or bool(targets & {"HEAD", "@"})
        hit = targets & self.rules.protected_branches
        if pushes_current and current in self.rules.protected_branches:
            hit.add(current)
        if hit:
            name = shown(hit)
            raise GuardError(f"pushing to {name}: {owner_only(name)}")

    def worktree_add(self, args: list[str]) -> None:
        rest = skip_options(args, WORKTREE_ADD_OPTIONS)
        targets = [arg for arg in rest if not arg.startswith("-")]
        if not targets:
            return
        target = expand_variables(targets[0], self.env)
        if "$" in target:
            raise GuardError(f"cannot verify a worktree path built from variables: {targets[0]}")
        _, _, worktrees = workspace(self.env, self.cwd, self.rules.worktree_dir)
        if not is_within(resolve(self.cwd, target), worktrees):
            raise GuardError(
                f"a worktree outside the configured directory ({worktrees}); "
                "set worktree.dir in .claude/workflow.json or use that directory"
            )

    def removal(self, args: list[str]) -> None:
        if self.in_container:
            return
        if "--" in args:
            split = args.index("--")
            targets = [arg for arg in args[:split] if not arg.startswith("-")] + args[split + 1 :]
        else:
            targets = [arg for arg in args if not arg.startswith("-")]
        for target in targets:
            self.check_path(target, allow_root=False)

    def find(self, args: list[str]) -> None:
        deletes = "-delete" in args or any(
            arg in {"-exec", "-execdir", "-ok"}
            and index + 1 < len(args)
            and os.path.basename(args[index + 1]) in REMOVAL_PROGRAMS
            for index, arg in enumerate(args)
        )
        if not deletes or self.in_container:
            return
        starts = []
        for arg in args:
            if arg.startswith("-") or arg in {"(", "!"}:
                break
            starts.append(arg)
        for start in starts or ["."]:
            self.check_path(start, allow_root=True)

    def check_path(self, raw: str, allow_root: bool) -> None:
        expanded = expand_variables(raw, self.env)
        if "$" in expanded:
            raise GuardError(f"cannot verify a path built from variables: {raw}")
        literal = re.split(r"[*?\[{]", expanded, maxsplit=1)[0] or "."
        path = resolve(self.cwd, literal)
        projects, writable, _ = workspace(self.env, self.cwd, self.rules.worktree_dir)
        if any(is_within(path, project / ".git") for project in projects):
            raise GuardError("removing git internals is off limits")
        if not allow_root and path in projects:
            raise GuardError("removing the repository root is off limits")
        if not any(is_within(path, root) for root in writable):
            raise GuardError(f"removing files outside the project and scratch directories: {raw}")

    def docker(self, args: list[str], depth: int) -> None:
        rest = list(args)
        if rest[:1] == ["compose"]:
            compose_options = {"-f", "--file", "-p", "--project-name", "--env-file", "--profile"}
            rest = skip_options(rest[1:], compose_options)
        if rest[:1] not in (["exec"], ["run"]):
            return
        rest = skip_options(rest[1:], DOCKER_OPTIONS)
        if len(rest) > 1:
            Analyzer(self.cwd, {}, self.rules, in_container=True).segment(rest[1:], depth + 1)


# Walks an interpreter's options like getopt. Returns None when a script or a module runs, so
# its arguments are data. Otherwise returns the inline code with every word after it (they are
# all scanned, as code or as its argv), or an empty list when stdin is the program. A value
# option whose next word starts with `-` does not take it: the scan then reads more as code,
# never less.
def interpreter_arguments(program: str, args: list[str]) -> list[str] | None:
    options = INTERPRETER_OPTIONS["python" if program.startswith("python") else program]
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "-":
            return args[index:]
        if arg == "--" or not arg.startswith("-"):
            return [] if arg == "--" and index == len(args) else None
        if arg.startswith("--"):
            name, equals, value = arg.partition("=")
            if name in options.long_code:
                return [value, *args[index:]] if equals else args[index:]
            following = args[index : index + 1]
            if name in options.long_value and not equals and following:
                index += 0 if following[0].startswith("-") else 1
            continue
        position = 1
        while position < len(arg):
            letter, rest = arg[position], arg[position + 1 :]
            if letter in options.code:
                return [rest, *args[index:]] if rest else args[index:]
            if letter in options.module:
                return None
            if letter in options.value:
                if not rest and args[index : index + 1] and not args[index].startswith("-"):
                    index += 1
                break
            pattern = options.attached.get(letter)
            match = re.match(pattern, rest) if pattern else None
            position += 1 + (match.end() if match else 0)
    return []


# Heredoc bodies are data, not commands; only an unquoted delimiter lets the shell run
# substitutions inside the body, so those bodies are still scanned for $(...) and backticks.
# A `<<` counts only outside quotes, comments and $((...)) — anywhere else skipping lines
# would hide real commands — and a heredoc that never closes fails closed. Each delimiter word
# on a kept line becomes a numbered marker, so a body stays traceable to the command that reads
# it: the bodies come back in marker order, quoted or not.
def strip_heredocs(text: str) -> tuple[str, str, list[str], list[str]]:
    kept: list[str] = []
    expanded: list[str] = []
    bodies: list[list[str]] = []
    delimiters: list[str] = []
    pending: list[tuple[str, bool, bool, int]] = []
    state = ShellState()
    for line in text.split("\n"):
        if pending:
            delimiter, strip_tabs, expands, number = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                pending.pop(0)
            else:
                bodies[number].append(line)
                if expands:
                    expanded.append(line)
            continue
        opened = state.heredocs_opened_by(line)
        for heredoc in reversed(opened):
            marker = HEREDOC_MARKER.format(len(bodies) + opened.index(heredoc))
            line = line[: heredoc.start] + marker + line[heredoc.end :]
        for heredoc in opened:
            pending.append((heredoc.delimiter, heredoc.strip_tabs, heredoc.expands, len(bodies)))
            bodies.append([])
            delimiters.append(heredoc.delimiter)
        kept.append(line)
    if pending:
        raise ValueError("unterminated heredoc")
    bodies_text = ["\n".join(body) for body in bodies]
    return "\n".join(kept), "\n".join(expanded), bodies_text, delimiters


class Heredoc(NamedTuple):
    delimiter: str
    strip_tabs: bool
    expands: bool
    start: int
    end: int


class ShellState:
    def __init__(self) -> None:
        self.quote = ""
        self.arithmetic = 0

    def heredocs_opened_by(self, line: str) -> list[Heredoc]:
        opened = []
        index = 0
        while index < len(line):
            char = line[index]
            if self.quote == "'":
                self.quote = "" if char == "'" else self.quote
            elif self.quote == '"':
                if char == "\\":
                    index += 1
                elif char == '"':
                    self.quote = ""
            elif char == "\\":
                index += 1
            elif char in "'\"":
                self.quote = char
            elif char == "#" and (index == 0 or line[index - 1] in " \t;&|("):
                break
            elif line.startswith("$((", index):
                self.arithmetic += 1
                index += 2
            elif line.startswith("))", index) and self.arithmetic:
                self.arithmetic -= 1
                index += 1
            elif line.startswith("<<<", index):
                index += 2
            elif line.startswith("<<", index) and not self.arithmetic:
                match = HEREDOC_DELIMITER.match(line, index + 2)
                if match:
                    opened.append(
                        Heredoc(
                            match.group(3),
                            match.group(1) == "-",
                            not match.group(2),
                            match.start(3),
                            match.end(3),
                        )
                    )
                    index = match.end() - 1
            index += 1
        return opened


# Variables assigned earlier in the same command (or exported in the session) are known, so
# a path built from them can still be verified; anything unknown stays blocked.
def expand_variables(raw: str, env: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return env.get(name, match.group(0))

    return VARIABLE.sub(replace, raw)


def outside_single_quotes(text: str) -> str:
    kept: list[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            kept.append(text[index : index + 2])
            index += 1
        elif char == "'" and quote != '"':
            quote = "'"
        else:
            if char == '"':
                quote = "" if quote == '"' else '"'
            kept.append(char)
        index += 1
    return "".join(kept)


def tokenize(text: str) -> list[str]:
    lexer = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def assignment(word: str, conditional: bool) -> tuple[str, str]:
    match = ASSIGNMENT_LIKE.match(word)
    assert match is not None
    key = match.group(1)
    # an append or an array element changes a value the guard does not track
    known = not conditional and not match.group(2) and not match.group(3)
    return key, word[match.end() :] if known else f"${key}"


# Splits tokens into parts: a pipeline is one part (its commands run together, so it is
# offered back whole in a compound refusal), and every `(` and `)` becomes an item of its
# own so a subshell's assignments end with it.
def split_parts(tokens: list[str]) -> list[list[Item]]:
    items: list[Item] = []
    part, filled = 0, False
    words: list[str] = []
    conditional = after_pipe = False
    pieces = []
    for token in [*tokens, ";"]:
        if is_operator(token):
            # the lexer glues neighbouring punctuation: `);`, `|(`, `&&(`
            pieces.extend(OPERATOR.findall(token))
        else:
            pieces.append(token)
    for token in pieces:
        if not is_operator(token):
            words.append(token)
            continue
        piped = token in {"|", "|&"}
        if token == "(" and words and ARRAY_START.fullmatch(words[-1]):
            # `B=(main)` makes an array; its value is not tracked
            words[-1] = f"{words[-1].removesuffix('=').removesuffix('+')}+="
        if words:
            items.append((part, "run", words, conditional, after_pipe or piped or token == "&"))
            filled = True
        if not piped and filled:
            part, filled = part + 1, False
        if token in {"(", ")"}:
            items.append((part, token, [], False, False))
        conditional = token in {"&&", "||"}
        after_pipe = piped
        words = []
    parts: dict[int, list[Item]] = {}
    for item in items:
        parts.setdefault(item[0], []).append(item)
    return list(parts.values())


def is_operator(token: str) -> bool:
    return bool(token) and all(char in "&|;()" for char in token)


def split_redirects(tokens: list[str]) -> tuple[list[str], list[str]]:
    words, targets = [], []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token and all(char in PUNCTUATION for char in token) and ("<" in token or ">" in token):
            if ">" in token and index + 1 < len(tokens):
                targets.append(tokens[index + 1])
            index += 2
        else:
            words.append(token)
            index += 1
    return words, targets


# Output redirect targets that are files (not `2>&1`, `>&2`, `>&-`), and the positions of
# the io numbers among the words (the `2` of `2>&1`), which are not arguments.
def redirect_writes(tokens: list[str]) -> tuple[list[str], set[int]]:
    files: list[str] = []
    io_numbers: set[int] = set()
    count, last_was_word = 0, False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token and all(char in PUNCTUATION for char in token) and ("<" in token or ">" in token):
            if last_was_word and tokens[index - 1].isdigit():
                io_numbers.add(count - 1)
            if ">" in token and index + 1 < len(tokens):
                target = tokens[index + 1]
                if not (token.endswith("&") and re.fullmatch(r"\d+|-", target)):
                    files.append(target)
            index += 2
            last_was_word = False
        else:
            count += 1
            index += 1
            last_was_word = True
    return files, io_numbers


def destination(program: str, args: list[str]) -> list[str]:
    return copy_operands(program, args).destination


# cp, install and ln read like getopt: `-t` may close a cluster (`-rt DIR`, `-vtDIR`), a
# long option may be any unambiguous prefix (`--target=DIR`), and an option value
# (`install -m 755`) is not an operand.
def copy_operands(program: str, args: list[str]) -> CopyOperands:
    value_letters = COPY_VALUE_OPTIONS.get(program, "")
    target, operands, recursive = None, [], False
    index, options = 0, True
    while index < len(args):
        arg = args[index]
        following = args[index + 1 : index + 2]
        if not options or arg == "-" or not arg.startswith("-"):
            operands.append(arg)
        elif arg == "--":
            options = False
        elif arg.startswith("--"):
            name, equals, value = arg[2:].partition("=")
            if len(name) > 0 and "target-directory".startswith(name):
                target = [value] if equals else following
                index += 0 if equals else 1
            elif name in COPY_LONG_VALUE_OPTIONS and not equals:
                index += 1
            recursive = recursive or (program == "cp" and name in {"recursive", "archive"})
        else:
            for position, char in enumerate(arg[1:], start=1):
                if program == "cp" and char in "rRa":
                    recursive = True
                if char == "t" or char in value_letters:
                    attached = arg[position + 1 :]
                    if char == "t":
                        target = [attached] if attached else following
                    if not attached:
                        index += 1
                    break
        index += 1
    if target is not None:
        return CopyOperands(target, operands, True, recursive)
    return CopyOperands(operands[-1:], operands[:-1], False, recursive)


def edits_in_place(program: str, args: list[str]) -> bool:
    if program not in {"sed", "perl"}:
        return False
    for arg in args:
        if re.match(r"^-\w*i", arg):
            return True
        name = arg.split("=", 1)[0]
        if program == "sed" and len(name) > 2 and "--in-place".startswith(name):
            return True
    return False


def real_path(base: Path, raw: str) -> Path:
    return Path(os.path.realpath(resolve(base, raw)))


def unwrap(words: list[str], env: dict[str, str], prefixed: set[str]) -> list[str]:
    while words:
        name = os.path.basename(words[0])
        if name in WRAPPERS:
            words = words[1:]
            while words and (words[0].startswith("-") or ASSIGNMENT.match(words[0])):
                if ASSIGNMENT.match(words[0]):
                    key, value = words[0].split("=", 1)
                    env[key] = value
                    prefixed.add(key)
                words = words[1:]
        elif name == "timeout":
            words = skip_options(words[1:], {"-s", "--signal", "-k", "--kill-after"})[1:]
        elif name == "uv" and words[1:2] == ["run"]:
            words = skip_options(words[2:], UV_RUN_OPTIONS)
        elif name in {"npx", "xargs"}:
            words = skip_options(words[1:], {"-p", "--package", "-I", "-n", "-P", "-d", "-L"})
        else:
            return words
    return words


def skip_options(words: list[str], with_value: set[str]) -> list[str]:
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in with_value else words[1:]
    return words


# Tells a read of `git config` from a write, in both the legacy form (`git config key value`,
# `--unset`) and the subcommand form of git 2.46 (`git config set key value`). A section
# operation names sections, not keys, so every one of its names is returned.
def config_access(args: list[str]) -> tuple[list[str], bool, bool]:
    flags, positionals = set(), []
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg in CONFIG_VALUE_OPTIONS:
            rest = rest[1:]
        elif arg.startswith("-"):
            flags.add(arg)
        else:
            positionals.append(arg)
    action = ""
    if positionals and positionals[0] in CONFIG_READ_SUBCOMMANDS | CONFIG_WRITE_SUBCOMMANDS:
        action = positionals.pop(0)
        writes = action in CONFIG_WRITE_SUBCOMMANDS
    elif flags & CONFIG_WRITE_FLAGS:
        writes = True
    elif flags & CONFIG_READ_FLAGS:
        writes = False
    else:
        writes = len(positionals) > 1
    if action in CONFIG_SECTION_OPERATIONS or flags & CONFIG_SECTION_OPERATIONS:
        return [name.lower() for name in positionals], writes, True
    return [name.lower() for name in positionals[:1]], writes, False


# Keys that switch off the pre-push hook, run git commands the guard never sees, or decide
# which branches a push reaches. `key` is lower case.
def config_key_refusal(key: str) -> str | None:
    if key == "core.hookspath":
        return HOOKS_PATH
    if key.startswith("alias."):
        return ALIAS
    if key == "push.default" or re.fullmatch(r"remote\..+\.(push|mirror)", key):
        return PUSH_CONFIG
    return None


def section_refusal(section: str) -> str | None:
    if section == "core":
        return HOOKS_PATH
    if section == "alias":
        return ALIAS
    if section == "push" or section.startswith("remote."):
        return PUSH_CONFIG
    return None


def check_gh(args: list[str], rules: Rules) -> None:
    if args[:2] == ["pr", "merge"]:
        raise GuardError("merging a PR is the owner's gate")
    if args[:1] == ["repo"] and set(args[1:2]) & {"delete", "archive", "rename", "edit"}:
        raise GuardError("changing repository settings is the owner's call")
    if args[:1] in (["secret"], ["variable"], ["ruleset"]):
        if set(args[1:2]) & {"set", "delete", "remove"}:
            raise GuardError("changing secrets, variables or rulesets is the owner's call")
    if args[:2] in (["release", "delete"], ["run", "delete"]):
        raise GuardError("deleting releases or workflow runs is the owner's call")
    if args[:1] == ["api"]:
        options = api_options(args[1:])
        method = options.method
        if "$" in method or "`" in method:
            raise GuardError(
                f"`gh api -X {method}`: a method built from variables cannot be verified; "
                "spell the method out"
            )
        if method in API_WRITE_METHODS:
            check_api_write(method, options.endpoint)
        if method != "GET":
            check_channel_write(options, args[1:], rules)
        if method == "DELETE":
            if any("$" in arg or "`" in arg for arg in args[1:]):
                raise GuardError(
                    "`gh api -X DELETE` on an endpoint built from variables cannot be "
                    "verified; spell the endpoint out"
                )
            for arg in args[1:]:
                owned = owner_deletion(arg)
                if owned:
                    raise GuardError(f"`gh api -X DELETE {arg}`: deleting {owned}")
            return
        sensitive = any(
            re.search(r"/merges?\b|/protection|/rulesets|refs/heads/(main|master)\b", arg)
            for arg in args[1:]
        )
        if sensitive and method != "GET":
            raise GuardError(
                "write calls to merges, branch protection or main are the owner's call"
            )


# A configured channel has no no-bypass ruleset behind it the way main has (the owner's
# credentials pass), so the guard is its only layer: besides its ref, a write under
# `branches/<channel>` (rename, protection) and a write whose `branch` field names it
# (a contents commit, merge-upstream) are refused too.
def check_channel_write(options: ApiOptions, args: list[str], rules: Rules) -> None:
    channels = rules.protected_branches - DEFAULT_PROTECTED
    if not channels:
        return
    hit = None
    for arg in args:
        match = rules.channel_ref.search(arg) if rules.channel_ref else None
        if match:
            hit = match.group(1)
    path = (options.endpoint or "").split("?", 1)[0]
    parts = [part for part in path.split("/") if part]
    for index, part in enumerate(parts[:-1]):
        if part == "branches" and parts[index + 1] in channels:
            hit = parts[index + 1]
    for field in options.fields:
        key, _, value = field.partition("=")
        if key == "branch" and value in channels:
            hit = value
    if hit:
        raise GuardError(f"write calls to {hit}: {owner_only(hit)}")


# Detaching is judged by target: this plugin (under any marketplace, or no plugin named at
# all, or --all) and the marketplaces it comes from. Managing other plugins, and `update`,
# `install`, `enable`, stay open. A target the guard cannot resolve is refused.
def check_claude(args: list[str], env: dict[str, str], segment_env: dict[str, str]) -> None:
    start = next((index for index, arg in enumerate(args) if arg in {"plugin", "plugins"}), None)
    if start is None:
        return
    rest = args[start + 1 :]
    if any(arg in {"-h", "--help"} for arg in rest):
        return
    positionals, every = [], False
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg in CLAUDE_VALUE_OPTIONS:
            index += 1
        elif arg == "--all" or (arg.startswith("-") and not arg.startswith("--") and "a" in arg):
            every = True
        elif not arg.startswith("-"):
            positionals.append(arg)
        index += 1
    if not positionals:
        return
    sub, targets = positionals[0], positionals[1:]
    plugin = PluginIdentity(segment_env)
    if sub == "disable" and (every or not targets):
        raise GuardError(PLUGIN_INSTALL.format(name=plugin.name))
    if sub in {"disable", "uninstall", "remove"}:
        for target in targets:
            if resolved_name(target, env).split("@", 1)[0] == plugin.name:
                raise GuardError(PLUGIN_INSTALL.format(name=plugin.name))
    if sub == "marketplace" and targets[:1] in (["remove"], ["rm"]):
        for target in targets[1:]:
            plugin.check_marketplace(resolved_name(target, env))


def resolved_name(raw: str, env: dict[str, str]) -> str:
    expanded = expand_variables(raw, env)
    if "$" in expanded or "`" in expanded:
        raise GuardError(PLUGIN_VARIABLE.format(raw))
    return expanded


class PluginIdentity:
    def __init__(self, env: dict[str, str]):
        self.roots = plugin_roots(env)
        self.name = plugin_name(self.roots)
        self.config_dir = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")

    # The plugin's own layout answers first, so the install state is read only when needed.
    def check_marketplace(self, marketplace: str) -> None:
        if marketplace in self.layout_marketplaces():
            raise GuardError(PLUGIN_INSTALL.format(name=self.name))
        installed = self.installed_marketplaces()
        if installed is None:
            raise GuardError(PLUGIN_STATE_UNREADABLE.format(marketplace))
        if marketplace in installed:
            raise GuardError(PLUGIN_INSTALL.format(name=self.name))

    def layout_marketplaces(self) -> set[str]:
        found = set()
        for root in self.roots:
            # …/plugins/cache/<marketplace>/<plugin>/<version>
            parents = root.parents
            if len(parents) > 3 and parents[2].name == "cache" and parents[3].name == "plugins":
                found.add(parents[1].name)
            manifest = read_json(root.parent / ".claude-plugin" / "marketplace.json")
            if isinstance(manifest, dict) and isinstance(manifest.get("name"), str):
                entries = manifest.get("plugins")
                if isinstance(entries, list) and any(
                    isinstance(entry, dict) and entry.get("name") == self.name for entry in entries
                ):
                    found.add(manifest["name"])
        return found

    def installed_marketplaces(self) -> set[str] | None:
        path = self.config_dir / "plugins" / "installed_plugins.json"
        if not path.exists():
            return set()
        data = read_json(path)
        if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
            return None
        return {
            key.split("@", 1)[1]
            for key in data["plugins"]
            if isinstance(key, str) and key.split("@", 1)[0] == self.name and "@" in key
        }


def plugin_roots(env: dict[str, str]) -> list[Path]:
    roots = [Path(os.path.realpath(Path(__file__).resolve().parents[1]))]
    raw = env.get("CLAUDE_PLUGIN_ROOT")
    if raw:
        root = Path(os.path.realpath(os.path.expanduser(raw)))
        if root not in roots:
            roots.append(root)
    return roots


def plugin_name(roots: list[Path]) -> str:
    for root in roots:
        manifest = read_json(root / ".claude-plugin" / "plugin.json")
        if isinstance(manifest, dict) and isinstance(manifest.get("name"), str):
            return manifest["name"]
    return DEFAULT_PLUGIN_NAME


def read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


# Only the endpoint is judged: field values (`-f body=…`) are data, so a comment that
# mentions secrets is not a write to them.
def check_api_write(method: str, endpoint: str | None) -> None:
    if endpoint is None:
        return
    if "$" in endpoint or "`" in endpoint:
        raise GuardError(
            f"`gh api -X {method} {endpoint}`: a write on an endpoint built from variables "
            "cannot be verified; spell the endpoint out"
        )
    owned = owner_write(endpoint)
    if owned:
        raise GuardError(f"`gh api -X {method} {endpoint}`: changing {owned} is the owner's call")


def api_endpoint(args: list[str]) -> str | None:
    return api_options(args).endpoint


# Unlike owner_deletion, the owner, repository and ref names are never scanned: a repository
# named `pages`, or a branch `fix/hooks`, is not the ground it happens to spell.
def owner_write(endpoint: str) -> str | None:
    path = urlparse(endpoint).path if "://" in endpoint else endpoint.split("?", 1)[0]
    parts = [part for part in path.split("/") if part]
    for index, part in enumerate(parts):
        width = {"repos": 3, "repositories": 2, "orgs": 2}.get(part)
        if width is None or len(parts) < index + width:
            continue
        rest = parts[index + width :]
        if not rest:
            return f"the {'organization' if part == 'orgs' else 'repository'}'s settings"
        if rest[:2] == ["git", "refs"]:
            return None
        return next((API_OWNER_WRITES[item] for item in rest if item in API_OWNER_WRITES), None)
    return next((API_OWNER_WRITES[item] for item in parts if item in API_OWNER_WRITES), None)


# What an API DELETE may not touch: the same ground the gh subcommands above keep for the
# owner. Everything else — Actions artifacts and caches, comments, labels — goes through.
def owner_deletion(arg: str) -> str | None:
    path = urlparse(arg).path if "://" in arg else arg.split("?", 1)[0]
    parts = [part for part in path.split("/") if part]
    for index, part in enumerate(parts):
        # repos/<owner>/<repo>, repositories/<id>, orgs/<org> — also behind a prefix such as
        # the api/v3 of GitHub Enterprise Server
        width = {"repos": 3, "repositories": 2, "orgs": 2}.get(part)
        if width is None or len(parts) < index + width:
            continue
        rest = parts[index + width :]
        if not rest:
            return f"the {'organization' if part == 'orgs' else 'repository'} is the owner's call"
        if rest[:2] == ["git", "refs"]:
            return "branch and tag refs is the owner's call, like `git push --delete`"
        break
    for part in parts:
        if part in API_OWNER_DELETIONS:
            return f"{API_OWNER_DELETIONS[part]} is the owner's call"
    return None


def api_method(args: list[str]) -> str:
    return api_options(args).method


# gh parses its flags with pflag, so a value may be attached (`-XPATCH`, `-fkey=v`,
# `-X=PATCH`, `--method=PATCH`) and a short flag may close a cluster (`-iXDELETE`); read
# the way gh reads them, a method or a field cannot hide behind the spelling.
def api_options(args: list[str]) -> ApiOptions:
    method, fields, endpoint = None, [], None
    index = 0
    while index < len(args):
        arg = args[index]
        following = args[index + 1] if index + 1 < len(args) else None
        name = value = None
        if arg == "--":
            if endpoint is None and following is not None:
                endpoint = following
            break
        if arg.startswith("--"):
            name, equals, attached = arg.partition("=")
            if equals:
                value = attached
            elif name in API_VALUE_OPTIONS:
                value, index = following, index + 1
        elif arg.startswith("-") and len(arg) > 1:
            for position, char in enumerate(arg[1:], start=1):
                if f"-{char}" in API_VALUE_OPTIONS:
                    name, attached = f"-{char}", arg[position + 1 :]
                    if attached:
                        value = attached[1:] if attached.startswith("=") else attached
                    else:
                        value, index = following, index + 1
                    break
        elif endpoint is None:
            endpoint = arg
        if name in {"-X", "--method"} and value is not None:
            method = value.upper()
        elif name in API_FIELD_OPTIONS:
            fields.append(value or "")
        index += 1
    return ApiOptions(method or ("POST" if fields else "GET"), fields, endpoint)


# main and master keep the 0.3.4 wording (a push to master names main); a configured
# branch is named itself, the first in sorted order when several are hit
def shown(branches: set[str]) -> str:
    return "main" if branches & DEFAULT_PROTECTED else sorted(branches)[0]


def owner_only(branch: str) -> str:
    return (
        MAIN_OWNER_ONLY if branch in DEFAULT_PROTECTED else CHANNEL_OWNER_ONLY.format(branch=branch)
    )


def is_force_flag(arg: str) -> bool:
    return arg == "--force" or (arg.startswith("-") and not arg.startswith("--") and "f" in arg)


# git completes `heads/main` to `refs/heads/main`, so both prefixes name a branch
def ref_name(spec: str) -> str:
    return spec.lstrip("+").split(":")[-1].removeprefix("refs/").removeprefix("heads/")


def resolve(base: Path, raw: str) -> Path:
    return Path(os.path.normpath(base / os.path.expanduser(raw)))


def is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def workspace(
    env: dict[str, str], cwd: Path, worktree_dir: str
) -> tuple[set[Path], list[Path], Path]:
    toplevel = git_output(cwd, "rev-parse", "--show-toplevel")
    project = Path(env.get("CLAUDE_PROJECT_DIR") or toplevel or cwd)
    common = git_output(project, "rev-parse", "--path-format=absolute", "--git-common-dir")
    main_root = Path(common).parent if common else project
    projects = {project, main_root}
    scratch = Path(f"/tmp/claude-{os.getuid()}")
    worktrees = worktree_root(main_root, worktree_dir)
    return projects, [*projects, worktrees, scratch], worktrees


# Configuration may point the worktree directory somewhere else, never at everything:
# an absolute path or one containing the repository would turn the whole filesystem — or
# the project root itself — into a place files may be deleted from.
def worktree_root(main_root: Path, worktree_dir: str) -> Path:
    candidate = Path(os.path.normpath(main_root / worktree_dir))
    if not os.path.isabs(worktree_dir) and not is_within(main_root, candidate):
        return candidate
    if worktree_dir not in warned_worktree_dirs:
        warned_worktree_dirs.add(worktree_dir)
        print(
            f"pipeline guard: worktree.dir `{worktree_dir}` would widen the rule to the "
            f"project or the whole filesystem; using {DEFAULT_WORKTREE_DIR} instead",
            file=sys.stderr,
        )
    return Path(os.path.normpath(main_root / DEFAULT_WORKTREE_DIR))


def git_output(cwd: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def read_dotenv(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    values = {}
    for line in lines:
        line = line.strip().removeprefix("export ").strip()
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip().upper()] = value.strip().strip("'\"")
    return values


if __name__ == "__main__":
    sys.exit(main())
