"""`Harness` adapter for calu's own coding agent on Pydantic AI."""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from calu.config import Config, default_model, user_env_file
from calu.harness.adapters.pydantic_ai.archive import PydanticAiArchive
from calu.harness.adapters.pydantic_ai.config import PYDANTIC_AI_SETTINGS_BRIDGE
from calu.harness.adapters.pydantic_ai.process import AgentProcess
from calu.harness.adapters.pydantic_ai.runner import PYDANTIC_AI_CAPABILITIES, PydanticAiRunner
from calu.harness.adapters.pydantic_ai.vocabulary import PYDANTIC_AI_VOCABULARY
from calu.harness.api.conversations import ConversationArchive
from calu.harness.api.harness import BriefingTerms, Capabilities, Installation, SessionSpec
from calu.harness.api.runner import Runner
from calu.harness.api.settings import SettingsBridge
from calu.harness.api.tools import ToolVocabulary
from calu.harness.pydantic_ai.prompts import unread_instructions
from calu.harness.pydantic_ai.sandbox import sandbox_problem
from calu.reporting import system_prompt_part


def model_of(config: Config) -> str:
    """Return the model a session on this harness uses.

    Args:
        config: Session configuration.

    Returns:
        `pydantic_ai.model`, or the model calu uses where none is named.
    """
    return config.pydantic_ai.model or default_model(config.claude.use_bedrock)


class PydanticAiHarness:
    """`Harness` adapter for calu's own coding agent on Pydantic AI."""

    name: str = "pydantic_ai"
    agent_name: str = "Pydantic AI"
    product_name: str = "Pydantic AI"
    terms: BriefingTerms = BriefingTerms(
        edit_tools="edit_file and write_file",
        refusal='as the call\'s result, which then starts with "The call was refused"',
        remarks=(
            'Notes and remarks below a tool\'s output, after the line "Supervisor note", the\n'
            "  settings note among them"
        ),
        channel="the program that runs your tools",
    )
    tools: ToolVocabulary = PYDANTIC_AI_VOCABULARY
    settings: SettingsBridge = PYDANTIC_AI_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = PydanticAiArchive()
    installation: Installation | None = None
    open_question_engine: Any | None = None

    def capabilities(self, config: Config) -> Capabilities:
        """Return what a session on this harness can do.

        Args:
            config: Session configuration.

        Returns:
            The capabilities, with `own_sandbox` as `pydantic_ai.sandbox` says.
        """
        return replace(PYDANTIC_AI_CAPABILITIES, own_sandbox=config.pydantic_ai.sandbox)

    def runner(self, spec: SessionSpec) -> Runner:
        """Build the runner of one session.

        Without `spec.run_as` this imports Pydantic AI; with it, only the agent's own process
        does, once the runner runs.

        Args:
            spec: Session launch specification.

        Returns:
            The runner; with `spec.run_as` one whose agent is a process of that user. The
            instruction for the report level follows calu's briefing in the system prompt.
        """
        cfg, model = spec.config.pydantic_ai, model_of(spec.config)
        parts = (spec.system_append, system_prompt_part(cfg.report_verbosity))
        append = "\n\n".join(part for part in parts if part)
        hidden = spec.hidden_env
        if spec.run_as is None:
            return PydanticAiRunner(
                spec.workspace, cfg, model, system_append=append, hidden_env=hidden
            )
        return AgentProcess(
            spec.workspace, cfg, model, spec.run_as, system_append=append, hidden_env=hidden
        )

    def failure_hint(self, error: str, config: Config) -> str:
        """Say what to check when a session failed.

        Args:
            error: Unused.
            config: Session configuration.

        Returns:
            Where the model and its provider's key are set.
        """
        _ = error
        return (
            f"Check the setting `pydantic_ai.model` ({model_of(config)}) and the API key of its "
            f"provider, in calu's environment, in {user_env_file()} or in `calu keys list`."
        )

    def login_hint(self, text: str, config: Config) -> str:
        """Recognise a provider that refused the key.

        Args:
            text: Assistant text, or the error that ended a turn.
            config: Session configuration.

        Returns:
            `failure_hint` if the text is Pydantic AI's error for the HTTP status 401 or 403;
            else "".
        """
        refused = any(f"status_code: {status}" in text for status in (401, 403))
        return self.failure_hint(text, config) if refused else ""

    def _missing(self, config: Config, workspace: Path) -> tuple[list[str], list[str]]:
        """Say what a session in a project lacks, and what calu has to assume for it.

        Args:
            config: Session configuration.
            workspace: The project directory.

        Returns:
            One entry per missing thing, as `missing` lists them, and the notes about a session
            that works: that the model's context window is not known and
            `pydantic_ai.context_window` is not set.
        """
        from pydantic_ai.models import infer_model

        from calu.harness.pydantic_ai.compaction import ASSUMED_WINDOW
        from calu.models import resolve_model

        found: list[str] = []
        notes: list[str] = []
        model = model_of(config)
        given = config.pydantic_ai
        try:
            window = infer_model(resolve_model(model)).context_window
        except Exception as exc:
            found.append(f"The model {model} cannot be used: {exc}")
        else:
            if window is None and given.context_window is None:
                notes.append(
                    f"calu does not know the context window of {model} and assumes "
                    f"{ASSUMED_WINDOW} tokens. `pydantic_ai.context_window` sets it."
                )
        if given.sandbox:
            problem = sandbox_problem(workspace, network=given.sandbox_network)
            if problem:
                found.append(
                    f"The agent's commands will be refused, because their sandbox does not "
                    f"start: {problem}. `pydantic_ai.sandbox` = false runs them without one."
                )
        return found, notes

    def missing(self, config: Config, environ: Mapping[str, str] | None = None) -> list[str]:
        """Say whether a usable model, with its key, or a working sandbox is missing.

        Imports Pydantic AI and starts bubblewrap once.

        Args:
            config: Session configuration.
            environ: Unused: Pydantic AI reads the keys from `os.environ`.

        Returns:
            One entry per missing thing: the model cannot be used (its key is missing, for
            example), or the sandbox is switched on and does not start. Empty if a session can
            work; an unknown context window is only named by `start_warnings`.
        """
        _ = environ
        # Any directory shows whether the sandbox starts. The user may not enter calu's own.
        return self._missing(config, Path(tempfile.gettempdir()))[0]

    def unread_instructions(self, workspace: Path, config: Config) -> str:
        """Say what of `AGENTS.md`, or of `CLAUDE.md` without one, the agent would not get.

        Args:
            workspace: The project directory.
            config: Unused.

        Returns:
            As `calu.harness.pydantic_ai.prompts.unread_instructions`.
        """
        _ = config
        return unread_instructions(workspace)

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
    ) -> list[str]:
        """Return what a user should know before a session starts.

        Args:
            config: Session configuration.
            environ: Unused.
            workspace: The project directory; None for the current one.

        Returns:
            What `missing` lists, for this directory, and that the model's context window is
            not known if `pydantic_ai.context_window` is not set either. That the sandbox is
            switched off is said for every harness alike (`calu.preflight`).
        """
        _ = environ
        found, notes = self._missing(config, workspace or Path.cwd())
        return found + notes


PYDANTIC_AI_HARNESS = PydanticAiHarness()
"""Singleton `Harness` adapter for calu's own coding agent."""
