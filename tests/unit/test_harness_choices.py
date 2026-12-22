"""What a new session can run on, from the settings (`calu.harness.choices`)."""

from typing import Any

from calu.config import Config
from calu.harness.choices import AgentChoice, choices, judging_nothing


def offered(**settings: Any) -> list[tuple[str, str | None]]:
    """List the choices under some settings, as (harness, model)."""
    return [(one.harness, one.model) for one in choices(Config.model_validate(settings))]


def test_without_settings_there_is_one_choice_and_nothing_to_ask() -> None:
    """Claude Code with its default model, as before there were other agents."""
    assert offered() == [("claude", "opus")]


def test_every_model_of_an_enabled_agent_is_a_choice_and_the_default_agent_comes_first() -> None:
    """The default model is on offer whether the list names it, and it is there once."""
    assert offered(
        harness="pydantic_ai",
        claude={"model": "opus", "models": ["haiku", "opus"]},
        antigravity={"enabled": False, "models": ["gemini-4-hydrogen-low"]},
        pydantic_ai={
            "enabled": True,
            "model": "mistral:mistral-5-flash",
            "models": ["anthropic:claude-haiku-5-5"],
        },
    ) == [
        ("pydantic_ai", "mistral:mistral-5-flash"),
        ("pydantic_ai", "anthropic:claude-haiku-5-5"),
        ("claude", "opus"),
        ("claude", "haiku"),
    ]


def test_an_agent_without_a_default_model_offers_its_own_default() -> None:
    """None stands for it, so that a client can say "default model"."""
    assert offered(claude={"enabled": False}, antigravity={"enabled": True}, harness="claude") == [
        ("antigravity", None)
    ]
    assert offered(
        claude={"enabled": False}, pydantic_ai={"enabled": True, "models": ["mistral:x"]}
    ) == [("pydantic_ai", None), ("pydantic_ai", "mistral:x")]


def test_the_enabled_agents_without_a_judgement_of_their_own_are_named() -> None:
    """Claude Code judges a call itself. Antigravity counts only once it is enabled."""
    assert judging_nothing(Config()) == []
    enabled = Config.model_validate({"antigravity": {"enabled": True}})
    assert judging_nothing(enabled) == ["Antigravity CLI"]


def test_no_enabled_agent_leaves_no_choice() -> None:
    """The start of a session then says what to enable."""
    assert offered(claude={"enabled": False}) == []


def test_the_key_of_a_choice_tells_agents_and_models_apart() -> None:
    """It is the value of a form field: two choices never share one."""
    config = Config.model_validate(
        {"antigravity": {"enabled": True}, "pydantic_ai": {"enabled": True, "models": ["a:b", "c"]}}
    )
    assert [one.key for one in choices(config)] == [
        "claude opus",
        "antigravity",
        "pydantic_ai",
        "pydantic_ai a:b",
        "pydantic_ai c",
    ]
    assert AgentChoice("pydantic_ai", "Pydantic AI", "a:b").key == "pydantic_ai a:b"
