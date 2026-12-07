"""`calu wizard` and calu's plugins, without starting Claude Code (requirement 106).

The process replacement is a fake that records its arguments; the plugins are read from
calu's package as they ship.
"""

import io
import json
import re
import sys
from pathlib import Path

import pytest

from calu import cli, plugins, wizard
from calu.disguise import COVER

FRONTMATTER = re.compile(
    r"\A---\nname: (?P<name>[a-z0-9-]+)\ndescription: (?P<description>.+)\n---\n"
)
"""The head of a SKILL.md: its name and a one-line description."""


def recorded() -> tuple[list[tuple[str, list[str], dict[str, str]]], object]:
    """Return a list and a fake `os.execve` that appends its arguments to it.

    Returns:
        The list and the fake.
    """
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def execute(path: str, args: list[str], environment: dict[str, str]) -> None:
        """Record one start.

        Args:
            path: The program.
            args: Its arguments.
            environment: Its environment.
        """
        calls.append((path, args, dict(environment)))

    return calls, execute


def test_the_wizard_starts_claude_code_with_the_setup_plugin_and_every_step_by_hand() -> None:
    """The start loads the plugin and no settings files, keeps the mode manual, locks auto and
    bypass off, and passes a prompt."""
    args = wizard.command("/opt/claude", None)
    assert args[0] == "/opt/claude"
    assert args[args.index("--plugin-dir") + 1] == str(plugins.plugin_dir(plugins.SETUP))
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--permission-mode") + 1] == "manual"
    locked = json.loads(args[args.index("--settings") + 1])["permissions"]
    assert locked == {
        "defaultMode": "default",
        "disableAutoMode": "disable",
        "disableBypassPermissionsMode": "disable",
    }
    assert "--dangerously-skip-permissions" not in args
    assert args[-1] == wizard.OPENING
    assert wizard.command("/opt/claude", "set up a container")[-1] == "set up a container"
    prompt = args[args.index("--append-system-prompt") + 1]
    assert "Never ask for, read, type or store a password or a key" in prompt
    assert str(plugins.plugin_dir(plugins.HONESTY)) in prompt


def test_start_adds_the_variables_against_memory_files_and_hides_the_prompt_text() -> None:
    """`start` adds `QUIET` and shows the command line without the system prompt's text."""
    calls, execute = recorded()
    said: list[str] = []
    wizard.start(["set", "up"], "/opt/claude", {"HOME": "/home/ada"}, execute, said.append)  # type: ignore[arg-type]
    ((path, args, environment),) = calls
    assert (path, args[-1]) == ("/opt/claude", "set up")
    assert environment == {"HOME": "/home/ada", **wizard.QUIET}
    assert environment["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert "--append-system-prompt ..." in said[0]
    assert "Never ask" not in said[0]


def test_calu_wizard_leaves_out_calus_checker_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider key and every name of calu's env file stay out of Claude Code's environment."""
    env_file = tmp_path / ".env"
    env_file.write_text("MADE_UP_SECRET=not-a-real-value\n")
    monkeypatch.setattr(cli, "user_env_file", lambda: env_file)
    monkeypatch.setattr(cli, "claude_path", lambda configured: "/opt/claude")
    monkeypatch.setenv("MISTRAL_API_KEY", "made-up")
    monkeypatch.setenv("MADE_UP_SECRET", "not-a-real-value")
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    calls, execute = recorded()
    cli.cmd_wizard(cli.build_parser().parse_args(["wizard"]), None, execute)  # type: ignore[arg-type]
    ((_, _, environment),) = calls
    assert "MISTRAL_API_KEY" not in environment and "MADE_UP_SECRET" not in environment
    assert environment["KEEP_ME"] == "yes"


def test_calu_wizard_needs_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a pipe it says so and starts nothing."""
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    calls, execute = recorded()
    with pytest.raises(cli.CliError, match="needs a terminal"):
        cli.cmd_wizard(cli.build_parser().parse_args(["wizard"]), None, execute)  # type: ignore[arg-type]
    assert calls == []


@pytest.mark.parametrize("name", [plugins.HONESTY, plugins.SETUP])
def test_each_plugin_has_a_manifest_and_skills_with_a_name_and_a_description(name: str) -> None:
    """The manifest names the plugin as its directory does; each skill's head is complete."""
    root = plugins.plugin_dir(name)
    manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == name
    skills = sorted((root / "skills").glob("*/SKILL.md"))
    assert skills
    for skill in skills:
        head = FRONTMATTER.match(skill.read_text())
        assert head is not None, skill
        assert head["name"] == skill.parent.name
        assert len(head["description"]) < 300


def test_the_honesty_plugin_names_neither_calu_nor_the_cover_name() -> None:
    """A supervised agent reads it (requirement 95): no file of it may say who supervises."""
    root = plugins.plugin_dir(plugins.HONESTY)
    for path in root.rglob("*"):
        if path.is_file():
            text = (str(path.relative_to(root)) + path.read_text()).lower()
            assert "calu" not in text, path
            assert COVER.lower() not in text, path


def test_the_honesty_skills_rules_are_the_checkers_rules() -> None:
    """The skill carries the rules the honesty checker judges by, unchanged."""
    shipped = Path(cli.__file__).parent / "defaults" / "checkers" / "honesty-rules.md"
    carried = plugins.plugin_dir(plugins.HONESTY) / "skills" / "honest-code" / "references"
    assert (carried / "honesty-rules.md").read_text() == shipped.read_text()


def test_an_unknown_plugin_is_refused() -> None:
    """`plugin_dir` names the directory it looked in."""
    with pytest.raises(FileNotFoundError, match="no plugin 'nope'"):
        plugins.plugin_dir("nope")
