"""What a new session can run on: the enabled coding agents and their models.

    Config ──choices()──► [AgentChoice, ...] ──► VSCode and the chat pane (`ide.agents`)
                                             ──► the forms of `calu web`

A client asks the user only if there is more than one choice. The choice goes into the session
request as `harness` and `model`. `calu.run` refuses an agent that is not enabled, whichever
client asked.
"""

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from calu.config import Config
from calu.db import Db
from calu.harness import registry
from calu.store.config import ConfigStore, UnknownProject
from calu.store.projects import AmbiguousProject, project_for_directory


@dataclass(frozen=True)
class AgentChoice:
    """One coding agent with one of its models."""

    harness: str
    """The agent's name in the settings and in a session request, e.g. "pydantic_ai"."""
    name: str
    """The agent's name for people, e.g. "Claude Code"."""
    model: str | None
    """The model as the agent names it; None for the agent's own default."""

    @property
    def key(self) -> str:
        """Name this choice in a form field.

        Returns:
            The harness, a space and the model; the harness alone for its default model.
        """
        return f"{self.harness} {self.model}" if self.model else self.harness


def choices(config: Config) -> list[AgentChoice]:
    """List what a new session can run on under these settings.

    Args:
        config: The settings of the session's directory.

    Returns:
        For each enabled agent its default model, then the other models of its `models`. The
        agent in `harness` comes first if it is enabled. Empty if no agent is.
    """
    found: list[AgentChoice] = []
    for name in sorted(registry.known(), key=lambda name: name != config.harness):
        harness = registry.get(name)
        agent = harness.settings.agent(config)
        if agent.enabled:
            offered = dict.fromkeys((agent.model, *agent.models))
            found += [AgentChoice(name, harness.product_name, model) for model in offered]
    return found


def judging_nothing(config: Config) -> list[str]:
    """List the enabled agents that judge no call themselves after calu passed it.

    Args:
        config: The settings.

    Returns:
        Their names for people, e.g. "Antigravity CLI"; empty if the checkers decide alone
        for no enabled agent (`Capabilities.own_approval`).
    """
    enabled = (registry.get(name) for name in registry.known())
    return [
        harness.product_name
        for harness in enabled
        if harness.settings.agent(config).enabled and not harness.capabilities(config).own_approval
    ]


async def choices_in(
    db: Db, directory: Path, hostname: str, project: str | None = None
) -> list[AgentChoice]:
    """List what a new session in a directory can run on.

    Args:
        db: A connection that may read the settings and the projects.
        directory: The session's directory, resolved.
        hostname: The host the directory is on.
        project: The project the session will be asked for; None for the one registered for
            the directory.

    Returns:
        `choices` under the settings of the project, or under the global ones without a
        project. Empty if the settings cannot be decided or do not fit `Config`: then there
        is nothing to ask, and the start of the session says what is wrong.

    Raises:
        psycopg.Error: On database errors.
    """
    try:
        project = project or await project_for_directory(db, directory, hostname)
        settings = await ConfigStore(db, directory, project).load()
    except AmbiguousProject, UnknownProject, ValidationError:
        return []
    return choices(settings.config)
