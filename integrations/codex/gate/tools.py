"""Classify Codex tool calls without executing commands or scanning the tree."""

import re
import shlex
from enum import Enum, auto
from pathlib import Path


class ToolEffect(Enum):
    READ = auto()
    CONTROL = auto()
    MAY_WRITE = auto()


_READ_FUNCTIONS = frozenset({
    "Read",
    "Glob",
    "Grep",
    "read_file",
    "list_dir",
    "grep_files",
    "view_image",
    "web_search",
    "web_search_preview",
    "list_mcp_resources",
    "list_mcp_resource_templates",
    "read_mcp_resource",
})
READ_TOOLS = _READ_FUNCTIONS | {"clock__curr_time"}
_FUNCTIONS = _READ_FUNCTIONS | {"Bash", "exec_command", "execcommand", "write_stdin", "apply_patch", "wait", "update_plan"}
_AGENT_CONTROLS = frozenset({"spawn_agent", "wait_agent", "list_agents", "close_agent"})
_CONTROL_TOOLS = _AGENT_CONTROLS | {"Agent", "wait", "update_plan"}


def tool_name(raw: str) -> str:
    """Normalize only known namespaces. A matching suffix cannot establish a read."""
    if raw in {"clockcurr_time", "clock.curr_time"}:
        return "clock__curr_time"
    # Some clients join the namespace and function without a separator.
    action = re.fullmatch(r"collaboration[.:/]?(\w+)", raw)
    if action and action[1] in _AGENT_CONTROLS | {"send_message"}:
        return action[1]
    function = re.fullmatch(r"functions[.:/](\w+)", raw)
    name = function[1] if function and function[1] in _FUNCTIONS else raw
    return "Bash" if name in {"exec_command", "execcommand"} else name


def observed_tool(item):
    """Match observable app-server operations to the tool used in the hook."""
    kind = item["type"]
    if kind == "commandExecution":
        return "write_stdin" if item.get("source") == "unifiedExecInteraction" else "Bash"
    if kind == "fileChange":
        return "apply_patch"
    if kind == "mcpToolCall":
        return f"mcp__{item['server']}__{item['tool']}"
    if kind == "dynamicToolCall":
        namespace = item.get("namespace")
        return tool_name(f"{namespace}.{item['tool']}" if namespace else item["tool"])
    if kind == "imageGeneration":
        return "image_gen"
    return ""


def shell_command(args: object) -> str:
    """Codex can expose the command as Bash.command or exec_command.cmd."""
    if not isinstance(args, dict):
        return ""
    command = args.get("command", args.get("cmd"))
    return command if isinstance(command, str) and command == args.get("cmd", command) else ""


def tool_effect(tool: str, args: object, *, status_command: str = "") -> ToolEffect:
    """Classify a normalized name. The hook separately authorizes roles and launches."""
    if tool in READ_TOOLS:
        return ToolEffect.READ
    if tool in _CONTROL_TOOLS:
        return ToolEffect.CONTROL
    if tool == "Bash" and read_only_shell(shell_command(args), status_command=status_command):
        return ToolEffect.READ
    return ToolEffect.MAY_WRITE


GIT_INSPECTIONS = frozenset(
    "status log diff show grep ls-files ls-tree rev-parse blame shortlog".split()
)
GIT_FLAGS = frozenset(
    (
        "-- --short --branch --porcelain --porcelain=v1 --porcelain=v2 --oneline --stat --name-only --name-status "
        "--cached --staged --no-color --check --numstat --show-toplevel --abbrev-ref "
        "--all --graph --no-patch --no-renames --no-ext-diff"
    ).split()
)
FIND_FLAGS = frozenset(
    "-name -iname -path -ipath -type -maxdepth -mindepth -print -print0 -o -a -not -prune -size".split()
)
RG_FLAGS = frozenset(
    (
        "-- --files --files-with-matches --hidden --no-ignore --no-heading --heading "
        "--fixed-strings --line-number --ignore-case --smart-case --count --stats "
        "--glob --type --type-not --max-count --context --color --no-config"
    ).split()
)
SIMPLE_INSPECTIONS = frozenset(
    (
        "pwd cd ls cat head tail nl wc grep cut stat du df which uname basename "
        "dirname readlink echo true false tr test sha256sum shasum"
    ).split()
)


def git_inspection(args: list[str]) -> bool:
    while args and args[0] in {"-C", "--no-pager"}:
        args = args[2:] if args[0] == "-C" else args[1:]
    if not args or args[0] not in GIT_INSPECTIONS:
        return False
    # Git accepts abbreviated long options and bundled short options, including
    # options that write files or launch a pager. Recognize only known forms.
    return all(
        not arg.startswith("-")
        or arg in GIT_FLAGS
        or re.fullmatch(r"-(?:[sbnpirElwF]+|[nUABC]?[0-9]+)", arg)
        for arg in args[1:]
    )


def inspection(words: list[str]) -> bool:
    if not words:
        return False
    name, *args = words
    if "/" in name:
        folder, _, name = name.rpartition("/")
        if folder not in {"/usr/bin", "/bin"}:
            return False
    if name == "git":
        return git_inspection(args)
    if name == "sed":
        return (
            len(args) >= 2
            and args[0] == "-n"
            and bool(
                re.fullmatch(r"\d+(?:,(?:\d+|\$))?p(?:;\d+(?:,(?:\d+|\$))?p)*", args[1])
            )
            and not any(arg.startswith("-") for arg in args[2:])
        )
    if name == "find":
        return all(not arg.startswith("-") or arg in FIND_FLAGS for arg in args)
    if name == "rg":
        return all(
            not arg.startswith("-")
            or arg.partition("=")[0] in RG_FLAGS
            or re.fullmatch(r"-([niwlsSvFHhcutTgUoeP]+|[ABCm][0-9]*)", arg)
            for arg in args
        )
    if name == "sort":
        return all(not arg.startswith("-") or arg in {"-r", "-u", "-n"} for arg in args)
    return name in SIMPLE_INSPECTIONS


def read_only_shell(command: str, *, status_command: str = "") -> bool:
    if not isinstance(command, str) or not command.strip() or len(command) > 16384:
        return False
    try:
        # Unwrap only literal scripts. Double quotes allow outer substitutions.
        wrapper = re.fullmatch(r"(?:/bin/)?(?:ba|z)?sh\s+-l?c\s+'([^']*)'", command)
        if wrapper:
            command = wrapper[1]
        # A status query is a read only as the complete command supplied by this run.
        if status_command and command == status_command:
            return True
        # shlex strips quotes. A quoted or escaped separator is an argument.
        if re.search(r"""['"][;&|]+['"]|\\[;&|]""", command):
            return False
        command = re.sub(r"(?<!\S)2>/dev/null(?=\s|$)", "", command)
        # Treat single-quoted patterns as data in simple commands. Otherwise
        # stay conservative about substitutions, globbing and redirection.
        syntax = command
        if '"' not in command and "\\'" not in command:
            syntax = re.sub(r"'[^']*'", "literal", command)
        if re.search(r"[<>()`{}$*?\[\x00]", syntax):
            return False
        for line in command.split("\n"):
            if not line.strip():
                continue
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            lexer.whitespace_split = True
            lexer.commenters = ""
            words = []
            for token in lexer:
                if token in {";", "&&", "||", "|", "&"}:
                    if not inspection(words):
                        return False
                    words = []
                elif token and not token.strip(";&|"):
                    return False
                else:
                    words.append(token)
            if words and not inspection(words):
                return False
    except ValueError:
        return False
    return True


def patch_paths(patch, cwd):
    paths = []
    for line in patch.splitlines():
        if line.startswith("*** ") and line not in ("*** Begin Patch", "*** End Patch", "*** End of File"):
            match = re.fullmatch(r"\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)", line)
            if not match:
                return []
            paths.append(match[1])
    if any(".." in Path(path).parts for path in paths):
        return []
    return [(Path(cwd) / path).resolve() for path in paths]


def patch_in_project(patch, cwd, root):
    paths = patch_paths(patch, cwd)
    project = Path(root)
    return bool(paths) and all(path.is_relative_to(project) and ".git" not in path.parts for path in paths)
