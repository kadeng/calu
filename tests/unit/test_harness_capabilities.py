"""Capability-gating tests for `Session` using a restricted `FakeHarness` (S6)."""

from pathlib import Path

import anyio
import pytest

from calu.harness.adapters.fake.harness import FakeHarness
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import Capabilities, Fork
from calu.protocol.messages import ChatImage, ChatSendParams
from calu.session import Session, SessionError
from calu.store import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings

pytestmark = pytest.mark.anyio


def _restricted_session(
    tmp_path: Path,
    capabilities: Capabilities,
    *,
    product_name: str = "Minimal Harness",
) -> Session:
    """Build a `Session` backed by a `FakeHarness` with custom `capabilities`."""
    script = FakeScript(turns=[[{"text": "ok"}]])
    harness = FakeHarness.from_script(script, capabilities=capabilities, product_name=product_name)
    return Session(
        tmp_path,
        default_settings(tmp_path),
        MemorySessionStore(),
        lambda: FakeRunner(script, tmp_path, capabilities=capabilities),
        Recorder(),
        checker_models=fake_models(),
        snapshot_root=tmp_path.parent / f"{tmp_path.name}-snapshots",
        harness=harness,
    )


async def test_session_refuses_unsupported_capabilities_naming_the_harness(tmp_path: Path) -> None:
    """Every optional request refuses cleanly with the harness name when its capability is off."""
    restricted = Capabilities(
        side_questions=False,
        usage_report=False,
        context_usage=False,
        model_switch=False,
        modes=(),
        refused_modes={},
        background_subagents=False,
        fork_at_turn=False,
        images=False,
    )
    session = _restricted_session(tmp_path, restricted, product_name="TinyHarness")

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        try:
            with pytest.raises(SessionError, match=r"TinyHarness.*side questions"):
                await session.ask_side("what is x?")

            with pytest.raises(SessionError, match=r"TinyHarness.*switching models"):
                await session.set_model("haiku")

            with pytest.raises(SessionError, match=r"TinyHarness.*permission modes"):
                await session.set_permission_mode("auto")

            with pytest.raises(SessionError, match=r"TinyHarness.*image"):
                await session.send_chat(
                    ChatSendParams(
                        text="look",
                        images=[ChatImage(media_type="image/png", data="AAAA")],
                    )
                )

            with pytest.raises(SessionError, match=r"TinyHarness.*background subagents"):
                await session.send_chat(ChatSendParams(text="hi", to="agent-1"))

            usage = await session.usage()
            assert usage.context is None

            panel = await session.usage_panel()
            assert "TinyHarness" in panel.claude_usage_problem
            assert "TinyHarness" in panel.account_limits_problem
        finally:
            await session.stop()


async def test_session_refuses_fork_at_turn_when_unsupported(tmp_path: Path) -> None:
    """Starting a fork before a specific turn refuses when `fork_at_turn` is False."""
    restricted = Capabilities(fork_at_turn=False)
    session = _restricted_session(tmp_path, restricted, product_name="NoForkHarness")

    async with anyio.create_task_group() as tg:
        with pytest.raises(SessionError, match=r"NoForkHarness.*forking before a specific turn"):
            await session.start(
                tg,
                resume_id="conv-1",
                fork=Fork(resume_at="e1", drops_turn="p2", before_turn=2),
            )


async def test_session_uses_harness_declared_modes_and_refusal_reasons(tmp_path: Path) -> None:
    """`set_permission_mode` validates against `runner.capabilities.modes` and `refused_modes`."""
    custom = Capabilities(
        modes=("default", "strict"),
        refused_modes={"yolo": "never allowed on CustomHarness"},
    )
    session = _restricted_session(tmp_path, custom, product_name="CustomHarness")

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        try:
            with pytest.raises(SessionError, match="never allowed on CustomHarness"):
                await session.set_permission_mode("yolo")
            with pytest.raises(
                SessionError, match=r"CustomHarness has no such mode.*default, strict"
            ):
                await session.set_permission_mode("unknown")
        finally:
            await session.stop()
