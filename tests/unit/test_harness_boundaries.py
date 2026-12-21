"""AST boundary tests for the coding-harness abstraction (S0 / T5).

Checks the five boundary rules from `agent/records/notes/harness-abstraction-design.md`
sections 2 and 8:

1. `sdk_isolation`: `claude_agent_sdk` is imported or looked up via `find_spec` only under
   `calu.harness.adapters.claude`.
2. `adapter_imports`: `calu.harness.adapters.*` is imported only by `calu.harness.registry`
   and the composition roots `calu.config` and `calu.cli`.
3. `quoted_tool_names`: Outside adapters (and `calu.checkers.policy` until S5), core modules
   do not compare against or embed Claude Code tool-name literals.
4. `tool_input_fields`: Outside adapters, core modules do not read Claude Code's raw
   `tool_input` keys directly.
5. `config_claude_access`: Outside adapters and composition roots, core modules do not access
   `config.claude` attributes directly.

Each rule has an `ENFORCED` flag that flips from False ("report" mode) to True ("fail" mode)
as its corresponding refactoring step completes (S1 -> S8).
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "calu"

# Flipped to True step-by-step as S1..S8 land:
ENFORCE_SDK_ISOLATION = True  # enforced since S3b
ENFORCE_ADAPTER_IMPORTS = True  # enforced since S3a
ENFORCE_QUOTED_TOOL_NAMES = True  # enforced since S5
ENFORCE_TOOL_INPUT_FIELDS = True  # enforced since S5
ENFORCE_CONFIG_CLAUDE = True  # enforced since S7

CLAUDE_TOOL_NAMES = frozenset(
    {
        "Bash",
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "NotebookRead",
        "AskUserQuestion",
        "SubagentHandback",
        "EnterWorktree",
        "ExitWorktree",
        "RemoteTrigger",
        "CronCreate",
        "CronDelete",
        "CronList",
        "DesignSync",
    }
)

CLAUDE_INPUT_FIELDS = frozenset(
    {
        "file_path",
        "notebook_path",
        "old_string",
        "new_string",
        "replace_all",
        "run_in_background",
        "dangerouslyDisableSandbox",
    }
)

ADAPTER_IMPORT_ALLOWLIST = frozenset(
    {
        "calu/harness/registry.py",
        "calu/config.py",
        "calu/cli.py",
    }
)


def _iter_src_files() -> list[tuple[str, ast.Module]]:
    """Parse every Python module under `src/calu`.

    Returns:
        Sorted list of `(relative_posix_path, ast_module)`.
    """
    parsed: list[tuple[str, ast.Module]] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(REPO_ROOT / "src").as_posix()
        parsed.append((rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)))
    return parsed


def _is_in_claude_adapter(rel: str) -> bool:
    """Return True if `rel` lives under `calu/harness/adapters/claude/`."""
    return rel.startswith("calu/harness/adapters/claude/")


def _is_in_any_adapter(rel: str) -> bool:
    """Return True if `rel` lives under `calu/harness/adapters/`."""
    return rel.startswith("calu/harness/adapters/")


def find_sdk_violations() -> list[str]:
    """Return locations outside `calu.harness.adapters.claude` referencing `claude_agent_sdk`."""
    violations: list[str] = []
    for rel, tree in _iter_src_files():
        if _is_in_claude_adapter(rel):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "claude_agent_sdk" or alias.name.startswith(
                        "claude_agent_sdk."
                    ):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and (
                    node.module == "claude_agent_sdk" or node.module.startswith("claude_agent_sdk.")
                ):
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "find_spec"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "claude_agent_sdk"
                ):
                    violations.append(f"{rel}:{node.lineno} find_spec('claude_agent_sdk')")
    return violations


def find_adapter_import_violations() -> list[str]:
    """Return locations importing `calu.harness.adapters.*` outside allowed composition roots."""
    violations: list[str] = []
    for rel, tree in _iter_src_files():
        if _is_in_any_adapter(rel) or rel in ADAPTER_IMPORT_ALLOWLIST:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("calu.harness.adapters"):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.startswith("calu.harness.adapters"):
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
    return violations


def find_quoted_tool_name_violations() -> list[str]:
    """Return core locations (outside adapters and clients) using Claude tool-name literals."""
    violations: list[str] = []
    # Front-end clients keep tool-name heuristics until Phase 2 (design section 4.4 / 7).
    client_prefixes = (
        "calu/tui/",
        "calu/web/",
        "calu/acp/",
        "calu/traces/",
        "calu/evals/",
    )
    for rel, tree in _iter_src_files():
        if _is_in_any_adapter(rel) or rel.startswith(client_prefixes):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                for item in (node.left, *node.comparators):
                    if isinstance(item, ast.Constant) and item.value in CLAUDE_TOOL_NAMES:
                        violations.append(f"{rel}:{node.lineno} compares {item.value!r}")
    return violations


def find_tool_input_field_violations() -> list[str]:
    """Return core locations reading Claude tool-input keys by string literal."""
    violations: list[str] = []
    client_prefixes = (
        "calu/tui/",
        "calu/web/",
        "calu/acp/",
        "calu/traces/",
        "calu/evals/",
    )
    for rel, tree in _iter_src_files():
        if _is_in_any_adapter(rel) or rel.startswith(client_prefixes):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in CLAUDE_INPUT_FIELDS
            ):
                violations.append(f"{rel}:{node.lineno} .get({node.args[0].value!r})")
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in CLAUDE_INPUT_FIELDS
            ):
                violations.append(f"{rel}:{node.lineno} [{node.slice.value!r}]")
    return violations


def find_config_claude_violations() -> list[str]:
    """Return core locations accessing `.claude` on a config object directly."""
    violations: list[str] = []
    allow = {
        "calu/config.py",
        "calu/cli.py",
        "calu/launch.py",  # LaunchSpec.claude is the executable path, not Config.claude
        "calu/web/settings.py",
        "calu/ide/database.py",
    }
    for rel, tree in _iter_src_files():
        if _is_in_any_adapter(rel) or rel in allow:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "claude":
                violations.append(f"{rel}:{node.lineno} .claude")
    return violations


def test_boundary_sdk_isolation() -> None:
    """`claude_agent_sdk` is imported or probed only inside `calu.harness.adapters.claude`."""
    found = find_sdk_violations()
    if ENFORCE_SDK_ISOLATION:
        assert found == [], "claude_agent_sdk referenced outside Claude adapter:\n" + "\n".join(
            found
        )
    else:
        assert found, "scanner sanity check: pre-refactoring SDK references should be detected"


def test_boundary_adapter_imports() -> None:
    """`calu.harness.adapters.*` is imported only by registry and composition roots."""
    found = find_adapter_import_violations()
    if ENFORCE_ADAPTER_IMPORTS:
        assert found == [], "adapter imported outside allowed roots:\n" + "\n".join(found)


def test_boundary_quoted_tool_names() -> None:
    """Core modules do not compare against Claude Code tool-name literals."""
    found = find_quoted_tool_name_violations()
    if ENFORCE_QUOTED_TOOL_NAMES:
        assert found == [], "Claude tool-name literals in core:\n" + "\n".join(found)
    else:
        assert found, "scanner sanity check: pre-refactoring tool literals should be detected"


def test_boundary_tool_input_fields() -> None:
    """Core modules do not read Claude Code raw `tool_input` field names."""
    found = find_tool_input_field_violations()
    if ENFORCE_TOOL_INPUT_FIELDS:
        assert found == [], "Claude tool_input field reads in core:\n" + "\n".join(found)
    else:
        assert found, "scanner sanity check: pre-refactoring field reads should be detected"


def test_boundary_config_claude_access() -> None:
    """Core modules read/write Claude settings through `SettingsBridge`, not `config.claude`."""
    found = find_config_claude_violations()
    if ENFORCE_CONFIG_CLAUDE:
        assert found == [], "direct .claude access in core:\n" + "\n".join(found)
    else:
        assert found, "scanner sanity check: pre-refactoring .claude reads should be detected"
