"""calu's core knows no coding harness by its tools, its inputs, its settings or its package.

Each scanner reads the syntax trees of `src/calu` and reports the places that break one rule
of `45923e43:agent/records/notes/harness-abstraction-design.md` (sections 2 and 8):

    imports       an adapter or its SDK is imported outside the adapters
    tool names    a string is exactly the name of one of Claude Code's tools
    inputs        a key is read from a raw tool input; the core reads the decoded `ToolCall`
    settings      the section `claude` of the configuration is read
    harness       the harness "claude" is asked for by name

The clients (`tui`, `web`, `acp`), the evaluation cases and the traces are not the core for the
rules about tools: they show calls to a person, or write calls down. A place that is right as it
is stands in `ALLOWED` with the reason. `test_the_scanners_find_what_they_are_for` plants each
violation, because a scanner that finds nothing would pass every other test.
"""

import ast
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from calu.harness.adapters.claude.tool_docs import TOOL_DOCS
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY

SRC = Path(__file__).resolve().parents[2] / "src"

NOT_CORE = ("calu/tui/", "calu/web/", "calu/acp/", "calu/traces/", "calu/evals/")
"""Packages that the rules about tools and inputs leave out."""

TOOL_NAMES = CLAUDE_VOCABULARY.known_tools() | set(TOOL_DOCS)
"""Claude Code's tools: those with a route of their own and those calu describes."""

ALLOWED: dict[str, dict[str, str]] = {
    "imports": {
        "calu/harness/registry.py": "it finds the adapters",
        "calu/config.py": "the configuration has a section per harness",
        "calu/cli.py": "`calu wizard` runs Claude Code itself",
    },
    "tool names": {
        "calu/context/foreign.py": "how Claude Code's own messages are told from the user's",
        "calu/harness/pydantic_ai/claude_rules.py": "it reads the rules in Claude Code's settings",
        "calu/ide/question.py": "code questions are answered by Claude Code",
        "calu/session/subagents.py": "the clients know the review of a result by this name",
    },
    "inputs": {
        "calu/steps.py": "`diff` is the input of calu's own write-set step",
        "calu/escalations.py": "`background` is the input of calu's own SubagentResult step",
        "calu/ide/question.py": "an editor's lookup, not a session's call",
    },
    "settings": {
        "calu/config.py": "it defines the section",
        "calu/cli.py": "`calu wizard`, and Bedrock mode",
        "calu/launch.py": "`LaunchSpec.claude` is a path",
        "calu/ide/database.py": "the editor's settings",
    },
    "harness": {
        "calu/asuser.py": "Claude Code's conversations are in the user's home",
        "calu/launch.py": "it starts Claude Code",
        "calu/doctor.py": "its findings about Claude Code",
        "calu/herd.py": "conversations started outside calu exist only for Claude Code",
        "calu/web/start.py": "conversations started outside calu exist only for Claude Code",
        "calu/ide/question.py": "code questions are answered by Claude Code",
        "calu/session/core.py": "the default of `Session`",
        "calu/tui/scenarios.py": "the scripted sessions of the demo play Claude Code",
    },
}
"""Rule -> file -> why it may."""

Scanner = Callable[[ast.AST], str]
"""Says what a node does against a rule; "" if nothing."""


def text_of(node: ast.AST | None) -> str:
    """Return a string constant's value.

    Args:
        node: Any node.

    Returns:
        The string; "" for every other node.
    """
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def name_of(node: ast.AST) -> str:
    """Return the last name of an expression: `tool_input` for `step.tool_input`.

    Args:
        node: Any node.

    Returns:
        The name; "" for an expression without one.
    """
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def imports(node: ast.AST) -> str:
    """Find an import of an adapter or of Claude's SDK, by statement or by name."""
    modules: list[str] = []
    if isinstance(node, ast.Import):
        modules = [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom) and node.module:
        modules = [f"{node.module}.{alias.name}" for alias in node.names]
    elif isinstance(node, ast.Call) and name_of(node.func) in ("import_module", "find_spec"):
        modules = [text_of(argument) for argument in node.args]
    found = [m for m in modules if m.startswith(("calu.harness.adapters", "claude_agent_sdk"))]
    return f"imports {found[0]}" if found else ""


def tool_names(node: ast.AST) -> str:
    """Find the name of a tool, wherever the string stands."""
    return f"names the tool {text_of(node)}" if text_of(node) in TOOL_NAMES else ""


def inputs(node: ast.AST) -> str:
    """Find a key read from something called `tool_input`, or from a call's `raw`."""
    if isinstance(node, ast.Subscript):
        source, key = node.value, text_of(node.slice)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        source, key = node.func.value, text_of(node.args[0]) if node.func.attr == "get" else ""
    else:
        return ""
    raw = name_of(source) == "tool_input" or (
        isinstance(source, ast.Attribute) and source.attr == "raw"
    )
    return f"reads {key!r}" if key and raw else ""


def settings(node: ast.AST) -> str:
    """Find an access to the section `claude`, by attribute or by name."""
    by_name = (
        isinstance(node, ast.Call)
        and name_of(node.func) == "getattr"
        and "claude" in [text_of(argument) for argument in node.args]
    )
    by_attribute = isinstance(node, ast.Attribute) and node.attr == "claude"
    return "reads the section claude" if by_name or by_attribute else ""


def harness(node: ast.AST) -> str:
    """Find `registry.get("claude")`."""
    asks = (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and name_of(node.func.value).endswith("registry")
        and [text_of(argument) for argument in node.args] == ["claude"]
    )
    return "asks for the harness claude" if asks else ""


SCANNERS: dict[str, Scanner] = {
    "imports": imports,
    "tool names": tool_names,
    "inputs": inputs,
    "settings": settings,
    "harness": harness,
}


def core_files(rule: str) -> Iterator[Path]:
    """List the files a rule holds for.

    Args:
        rule: The rule.

    Yields:
        Every module of calu outside the adapters, without `NOT_CORE` for the rules about
        tools.
    """
    for path in sorted((SRC / "calu").rglob("*.py")):
        name = path.relative_to(SRC).as_posix()
        if name.startswith("calu/harness/adapters/"):
            continue
        if rule in ("tool names", "inputs") and name.startswith(NOT_CORE):
            continue
        yield path


@pytest.mark.parametrize("rule", SCANNERS)
def test_the_core_keeps_the_rule(rule: str) -> None:
    """No file breaks the rule but those that may, and each of those still needs to."""
    found: dict[str, list[str]] = {}
    for path in core_files(rule):
        name = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if said := SCANNERS[rule](node):
                found.setdefault(name, []).append(f"{name}:{getattr(node, 'lineno', 0)} {said}")
    broken = [line for name, lines in found.items() if name not in ALLOWED[rule] for line in lines]
    assert broken == []
    assert set(ALLOWED[rule]) - set(found) == set(), "exceptions that nothing needs any more"


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        ("imports", "import claude_agent_sdk"),
        ("imports", "from calu.harness.adapters.claude import harness"),
        ("imports", "from calu.harness import adapters"),
        ("imports", "importlib.import_module('calu.harness.adapters.claude')"),
        ("imports", "find_spec('claude_agent_sdk')"),
        ("tool names", "step.tool_name == 'Ba' 'sh'"),
        ("tool names", "step.tool_name in ('Bash', 'Edit')"),
        ("tool names", "SHELL = frozenset({'Bash'})"),
        ("tool names", "match name:\n    case 'Read':\n        pass"),
        ("inputs", "step.tool_input.get('command')"),
        ("inputs", "tool_input['edits']"),
        ("inputs", "call.raw.get('prompt', '')"),
        ("settings", "config.claude.model"),
        ("settings", "getattr(config, 'claude')"),
        ("harness", "harness_registry.get('claude').tools"),
    ],
)
def test_the_scanners_find_what_they_are_for(rule: str, code: str) -> None:
    """Each planted violation is found by the scanner of its rule."""
    assert any(SCANNERS[rule](node) for node in ast.walk(ast.parse(code)))
