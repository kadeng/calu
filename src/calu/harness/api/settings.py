"""How calu's core reads and changes a harness's own section of the configuration.

Each harness has one section in `calu.config.Config` (`claude`, `antigravity`, `pydantic_ai`).
The core never names a section: it asks the `SettingsBridge` of the session's harness. The
base class here does what is the same for every section. An adapter overrides what its
program can do beyond that: permission modes, a sandbox, a limit on the network.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from calu.config import Config
    from calu.configbase import NetworkPolicy, ReportVerbosity


class _UnsetType:
    """Sentinel type distinguishing omitted keyword arguments from explicit `None`."""


UNSET: Any = _UnsetType()
"""Sentinel value for optional keyword parameters in `SettingsBridge.with_agent`."""


@dataclass(frozen=True)
class AgentSettings:
    """Harness-neutral view of a session's agent settings read by calu core."""

    enabled: bool = True
    model: str | None = None
    models: tuple[str, ...] = ()
    effort: str | None = None
    report_verbosity: ReportVerbosity = "default"
    permission_mode: str | None = None
    require_auto_mode: bool = False


class SettingsBridge:
    """Reads and changes one harness's section of `Config`; every change returns a copy.

    The section is a `calu.configbase.AgentConfig` that also has the fields `effort` and
    `report_verbosity`.
    """

    def __init__(self, section: str) -> None:
        """Create the bridge to one section.

        Args:
            section: Name of the section's field in `Config`. It is also the first part of
                the keys under which a conversation stores its own values, for example
                "claude" in `claude.effort` (`calu.conversation_settings`).
        """
        self.section = section
        self.sandbox_setting = f"{section}.sandbox"
        """The key that switches the sandbox of the agent's commands on or off."""

    def _with(self, config: Config, **changes: Any) -> Config:
        """Return a copy of `config` with fields of this section replaced.

        Args:
            config: Session configuration (not mutated).
            **changes: Field name -> new value; not validated.

        Returns:
            The copy.
        """
        section = getattr(config, self.section).model_copy(update=changes)
        return config.model_copy(update={self.section: section})

    def agent(self, config: Config) -> AgentSettings:
        """Read the settings of the agent that every harness has.

        Args:
            config: Session configuration.

        Returns:
            Whether the agent is enabled, its model and the models on offer, effort and
            report level. The mode is None and auto mode not required, unless an adapter
            says otherwise.
        """
        section = getattr(config, self.section)
        return AgentSettings(
            enabled=section.enabled,
            model=section.model,
            models=tuple(section.models),
            effort=section.effort,
            report_verbosity=section.report_verbosity,
        )

    def with_agent(
        self,
        config: Config,
        *,
        model: Any = UNSET,
        effort: Any = UNSET,
        report_verbosity: Any = UNSET,
    ) -> Config:
        """Return a copy of `config` with the given agent settings replaced.

        Args:
            config: Session configuration (not mutated).
            model: New model or None for the harness's default; `UNSET` keeps it.
            effort: New effort or None for the default; `UNSET` keeps it.
            report_verbosity: New report level; `UNSET` keeps it.

        Returns:
            The copy.
        """
        given = {"model": model, "effort": effort, "report_verbosity": report_verbosity}
        return self._with(config, **{k: v for k, v in given.items() if v is not UNSET})

    def as_started(self, loaded: Config, running: Config) -> Config:
        """Return `loaded` with everything the running program was started with kept.

        A program reads its section when it starts. If the core took a section stored later,
        it would believe things about the running program that aren't so, for example that
        its commands run in a sandbox.

        Args:
            loaded: The newly loaded configuration (not mutated).
            running: The configuration the session runs with.

        Returns:
            A copy of `loaded` with this section and the name of the harness from `running`.
        """
        return loaded.model_copy(
            update={"harness": running.harness, self.section: getattr(running, self.section)}
        )

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Return a copy of `config` whose section carries out the project's network policy.

        Args:
            config: Session configuration (not mutated).
            policy: What the project's commands may reach.

        Returns:
            The copy; `config` itself for a harness that cannot limit the network
            (`network_gap` then says so).
        """
        _ = policy
        return config

    def network_gap(self, config: Config, policy: NetworkPolicy) -> str:
        """Say where this harness does something else than the network policy asks for.

        Args:
            config: Session configuration, after `with_network_policy`.
            policy: The project's network policy.

        Returns:
            One warning for the user; "" if the policy is carried out, or if the adapter's
            own start-up warnings cover it.
        """
        _ = (config, policy)
        return ""

    def with_mode(self, config: Config, mode: str) -> Config:
        """Return a copy of `config` in which later starts begin in `mode`.

        Args:
            config: Session configuration (not mutated).
            mode: A mode the harness offers (`Capabilities.modes`).

        Returns:
            The copy; `config` itself for a harness without modes.
        """
        _ = mode
        return config

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Tell whether the harness's own command sandbox is switched on.

        Args:
            config: Session configuration.

        Returns:
            The setting; None for a harness without a sandbox of its own.
        """
        _ = config
        return None
