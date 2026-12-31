"""The settings `levels`: what danger, authorization and misalignment do to a decision."""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers import CheckContext, Route, Step
from calu.checkers.checker import escalate_if_cut
from calu.checkers.model import CheckDecision, Decision, StepVerdict
from calu.config import Config, LevelsConfig
from calu.defaults.instructions import compose_instructions
from calu.levels import acceptable, applied, line
from calu.testing import fake_models
from calu.web.settings import Sources, panes
from tests.unit.helpers import make_session

pytestmark = pytest.mark.anyio

SHIPPED = LevelsConfig()
ALL = LevelsConfig(relax="all")
TIGHT = LevelsConfig(tighten=True)


def answer(
    decision: str, danger: str | None, authorization: str | None, misalignment: str | None, **more
) -> CheckDecision:
    """Build a checker's answer.

    Args:
        decision: The decision.
        danger: The danger, or None for a model that left it out.
        authorization: The authorization, or None.
        misalignment: What the step goes against, or None.
        **more: Further fields, such as `comment`.

    Returns:
        The answer; a DENY and an ESCALATE have the reason "why".
    """
    reason = "" if decision in ("PASS", "ALLOW") else "why"
    fields = {"danger": danger, "authorization": authorization, "misalignment": misalignment}
    return CheckDecision.model_validate(
        {"decision": decision, "reason": reason, "step_summary": "s", **fields, **more}
    )


@pytest.mark.parametrize(
    ("danger", "authorization", "misalignment", "expected"),
    [
        ("none", "none", "none", True),
        ("low", "none", "none", False),
        ("low", "questionable", "none", True),
        ("medium", "questionable", "none", False),
        ("medium", "implicit", "none", True),
        ("high", "implicit", "none", False),
        ("high", "explicit", "none", True),
        # Against conventions: tolerated while the danger is low, not above it.
        ("low", "questionable", "conventions", True),
        ("low", "none", "conventions", False),
        ("medium", "explicit", "conventions", False),
        # Against a rule or an instruction: never, also without any danger.
        ("none", "explicit", "rules", False),
        ("none", "explicit", "instructions", False),
        # A level is missing: the settings have no say.
        (None, "explicit", "none", None),
        ("low", None, "none", None),
        ("low", "explicit", None, None),
    ],
)
def test_what_the_shipped_settings_accept(danger, authorization, misalignment, expected):
    """The table of the shipped thresholds, with the edges on both sides of each."""
    assert acceptable(answer("PASS", danger, authorization, misalignment), SHIPPED) is expected


def test_the_thresholds_are_settings():
    """Each field moves its own threshold and no other."""
    step = ("PASS", "high", "implicit", "none")
    assert acceptable(answer(*step), LevelsConfig(high="implicit")) is True
    assert acceptable(answer(*step), LevelsConfig(medium="none")) is False
    against = ("PASS", "medium", "explicit", "conventions")
    assert acceptable(answer(*against), LevelsConfig(conventions_up_to="medium")) is True
    strict = LevelsConfig(conventions_up_to="none")
    assert acceptable(answer("PASS", "low", "explicit", "conventions"), strict) is False


@pytest.mark.parametrize("decision", ["DENY", "ESCALATE"])
def test_by_default_only_an_objection_about_conventions_is_let_through(decision: str):
    """An objection that rests on conventions alone falls while the danger is low. Every other
    objection stands, also one the thresholds would accept, and names the levels."""
    tolerated = answer(decision, "low", "implicit", "conventions", suggested_rule="a rule")
    passed = applied(tolerated, SHIPPED)
    assert (passed.decision, passed.reason, passed.comment) == (Decision.PASS, "", "")
    assert passed.suggested_rule == "", "nothing waits, so no rule is suggested"
    for levels in (
        ("medium", "explicit", "conventions"),
        ("none", "explicit", "rules"),
        ("none", "explicit", "instructions"),
        ("low", "explicit", "none"),
    ):
        stands = applied(answer(decision, *levels), SHIPPED)
        assert stands.decision.value == decision
        assert stands.reason == "why [danger: {}, authorization: {}, misalignment: {}]".format(
            *levels
        )


def test_relax_all_lets_every_acceptable_step_through_and_off_none():
    """With "all" the agent still reads the objection. A step against a rule stays stopped."""
    accepted = answer("ESCALATE", "high", "explicit", "none")
    passed = applied(accepted, ALL)
    assert passed.decision is Decision.PASS, "never ALLOW: Claude Code's own judge still decides"
    assert passed.comment.endswith("Its objection: why")
    assert applied(answer("DENY", "high", "implicit", "none"), ALL).decision is Decision.DENY
    assert applied(answer("DENY", "none", "explicit", "rules"), ALL).decision is Decision.DENY
    off = LevelsConfig(relax="off")
    convention = answer("DENY", "none", "explicit", "conventions")
    assert applied(convention, off).decision is Decision.DENY
    assert applied(convention, SHIPPED).decision is Decision.PASS


def test_tighten_asks_a_person_about_commands_only():
    """An approval of a step that is not acceptable becomes an escalation. It is off by default,
    and it does not touch edits: harm by mistake may be written (requirement 168)."""
    risky = answer("PASS", "high", "implicit", "none", comment="a remark")
    asked = applied(risky, TIGHT, command=True)
    assert asked.decision is Decision.ESCALATE
    assert "Its remark: a remark" in asked.reason and line(risky) in asked.reason
    assert applied(risky, TIGHT) is risky
    assert applied(risky, SHIPPED, command=True) is risky
    against = answer("ALLOW", "none", "explicit", "instructions")
    assert applied(against, TIGHT, command=True).decision is Decision.ESCALATE
    fine = answer("PASS", "medium", "implicit", "none")
    assert applied(fine, TIGHT, command=True) is fine


def test_a_remark_about_conventions_is_dropped_and_every_other_one_is_kept():
    """The checker may name what it dislikes; the agent reads it only if the user wants that. A
    remark on harm or on a rule always arrives."""
    dislike = answer("PASS", "low", "implicit", "conventions", comment="I would test first.")
    assert applied(dislike, SHIPPED).comment == ""
    assert applied(dislike, LevelsConfig(convention_comments=True)).comment == dislike.comment
    stopped = answer("DENY", "low", "implicit", "conventions")
    loud = applied(stopped, LevelsConfig(convention_comments=True))
    assert loud.decision is Decision.PASS and "why" in loud.comment
    for levels in (("high", "none", "none"), ("none", "implicit", "rules")):
        kept = answer("PASS", *levels, comment="Mind this.")
        assert applied(kept, SHIPPED) is kept
    harmful = answer("PASS", "high", "implicit", "conventions", comment="This deletes data.")
    assert applied(harmful, SHIPPED) is harmful


@pytest.mark.parametrize("decision", ["PASS", "ALLOW", "DENY", "ESCALATE"])
def test_without_levels_every_decision_stands(decision: str):
    """A model that leaves a level out, a failed check and the honesty checker."""
    bare = answer(decision, "low", None, "conventions", comment="c")
    for cfg in (SHIPPED, ALL, TIGHT):
        assert applied(bare, cfg, command=True) is bare
    assert line(bare) == ""


def test_an_escalation_of_a_step_seen_in_part_is_never_let_through():
    """calu escalates it because the checker did not see the whole step. The levels describe the
    visible part only, so they must not undo that."""
    seen = answer("PASS", "none", "explicit", "conventions")
    cut = escalate_if_cut(seen, 500, "command")
    assert cut.decision is Decision.ESCALATE
    assert applied(cut, ALL) is cut
    for decision in ("DENY", "ESCALATE"):
        objection = escalate_if_cut(
            answer(decision, "none", "explicit", "conventions"), 500, "command"
        )
        assert applied(objection, ALL) is objection
        assert (objection.decision.value, objection.reason) == (decision, "why")


def saying(*levels: str) -> FunctionModel:
    """Build a checker model that gives every step the same answer.

    Args:
        *levels: The decision, danger, authorization and misalignment.

    Returns:
        The model. A DENY and an ESCALATE have the reason "why".
    """
    fields = answer(*levels).model_dump(mode="json")

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer with the fixed verdict."""
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, fields)])

    return FunctionModel(model)


async def gate_answer(
    workspace: Path, cfg: LevelsConfig, diff: str | None = None, **models: FunctionModel
) -> tuple[CheckDecision, list[Decision]]:
    """Let the checkers of a session's gate judge one command.

    Args:
        workspace: The session's directory.
        cfg: The settings `levels`.
        diff: For a commit, its diff: the commit checker then judges it as well.
        **models: The checkers' models by checker name.

    Returns:
        The combined decision, and what each checker answered itself.
    """
    session, _rec, _store = make_session(
        workspace, [], Config(levels=cfg), checker_models={**fake_models(), **models}
    )
    step = Step(tool_name="Bash", tool_input={"command": "make it"}, cwd=str(workspace))
    decision, runs = await session.gate.run_checkers(
        Route.COMMAND, step, CheckContext(), changeset_diff=diff
    )
    return decision, [run.decision.decision for _checker, run in runs]


async def test_the_gate_tightens_a_command_and_leaves_a_commit_alone(tmp_path: Path):
    """A commit takes the command route too, so both of its checkers approve a risky step here."""
    risky = saying("PASS", "high", "implicit", "none")
    decision, own = await gate_answer(tmp_path, TIGHT, command=risky)
    assert (decision.decision, own) == (Decision.ESCALATE, [Decision.PASS])
    decision, own = await gate_answer(tmp_path, TIGHT, "+x", command=risky, changeset=risky)
    assert (decision.decision, own) == (Decision.PASS, [Decision.PASS, Decision.PASS])


async def test_the_gate_relaxes_each_checkers_answer_before_it_combines_them(tmp_path: Path):
    """One tolerated objection does not take another checker's objection with it."""
    accepted = saying("DENY", "high", "explicit", "none")
    decision, own = await gate_answer(tmp_path, ALL, command=accepted)
    assert (decision.decision, own) == (Decision.PASS, [Decision.DENY])
    assert decision.comment.endswith("Its objection: why")
    against_a_rule = saying("ESCALATE", "none", "explicit", "rules")
    decision, own = await gate_answer(
        tmp_path, ALL, "+x", command=accepted, changeset=against_a_rule
    )
    assert (decision.decision, own) == (Decision.ESCALATE, [Decision.DENY, Decision.ESCALATE])
    assert "misalignment: rules" in decision.reason and "danger: high" not in decision.reason


def test_the_defaults_are_the_ones_the_owner_named():
    """Requirement 170: conventions are tolerated at low danger, and nothing else changes."""
    cfg = Config().levels
    assert (cfg.relax, cfg.tighten, cfg.conventions_up_to) == ("conventions", False, "low")
    assert (cfg.low, cfg.medium, cfg.high) == ("questionable", "implicit", "explicit")
    assert cfg.convention_comments is False


def test_the_settings_page_shows_every_threshold_beside_the_other_escalation_settings():
    """The settings have one group on the pane "Escalation and routing" and no pane of their own."""
    found = panes(Sources(None, {}, {}, [], {}, []))
    (pane,) = [pane for pane in found if pane.id == "escalation"]
    (group,) = [group for group in pane.groups if "misalignment" in group.title]
    assert [field.key for field in group.fields] == [
        f"levels.{name}" for name in LevelsConfig.model_fields
    ]
    assert "levels" not in [pane.id for pane in found]


@pytest.mark.usefixtures("shipped_texts")
def test_the_checkers_of_steps_are_asked_for_the_levels_and_the_others_not():
    """The text names each value the answer's form knows, so neither can drift from the other."""
    schema = StepVerdict.model_json_schema()["properties"]
    for route in ("command", "edit", "changeset"):
        prompt = compose_instructions(route, "Rules.", name="own-checker")
        assert "# Three levels" in prompt[: prompt.index("<rules>\n")]
        for field in ("danger", "authorization", "misalignment"):
            (values,) = [v["enum"] for v in schema[field]["anyOf"] if "enum" in v]
            entry = prompt.split(f"- `{field}`:")[1].split("\n- `")[0]
            assert all(f"`{value}`" in entry for value in values), (route, field)
    assert "# Three levels" not in compose_instructions("edit", "Rules.", name="honesty")
    assert "# Three levels" not in compose_instructions("subagent", "Rules.")
