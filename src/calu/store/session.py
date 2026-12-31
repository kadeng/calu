"""What a running session writes to the database.

Design: 45923e43:agent/records/PLAN.md §7, REQUIREMENTS 11.

    calu run ──► SessionStore.start          sessions row, state "starting"
                 set_state                   every state change
                 (45923e43:agent/records/PLAN.md §3.1)
                 add_step  ─► decide_step ─► finish_step        one row per tool call
                 add_checker_run             one row per checker model call
                 open_escalation ─► escalation ─► close_escalation
                 add_comment                 a user's comment on a selection
                 save_turn, save_summary     condensed conversation for the checkers
                 set_address, add_agent, update_agents
                                             how to reach the process, and its agent tree
                 end                         state "stopped" or "failed", ended_at

`SessionStore` is the interface the session orchestrator uses. `DatabaseSessionStore` implements
it against PostgreSQL with the rights of the user login (`calu_admin`, D265); `MemorySessionStore`
(`calu.store.memory`) implements it without a database, for unit tests.

Escalations can be resolved from two sides (agent/records/PLAN.md D28):

- an **operator** resolves any escalation in the database (`calu_resolve_escalation`, used by
  `calu resolve` and by a herd interface with its own database login); the waiting session
  notices it through `escalation_resolved` or its poll;
- a **client of the session** — `calu attach`, the ACP adapter, an IDE panel — has no database
  login and tells the session, which records the decision with `decide_escalation`
  (`calu_client_decision`). That function resolves only an escalation of this session, requires
  the hash of one of its client tokens, and records in `resolved_by` that a client decided.

`close_escalation` stays for a genuine cancellation: the session stopped, the turn was
interrupted, or nobody answered in time.
"""

import hashlib
import json
import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import psycopg
from pydantic import BaseModel, TypeAdapter

from calu.comments import Comment
from calu.context.foreign import own_words
from calu.context.turns import StepRecord, TurnRecord
from calu.db import Db
from calu.harness.api import ToolDefinition
from calu.protocol.messages import (
    AgentInfo,
    ChatImage,
    CheckerRunInfo,
    EscalationContextResult,
    SessionHistoryResult,
    SessionSummary,
    State,
    StoredStep,
)
from calu.store import lineage, open_honesty, tools, trust
from calu.store.open_honesty import OpenItem
from calu.store.trust import TrustSource

EscalationState = Literal["open", "allowed", "denied", "answered", "cancelled"]
"""States of an `escalations` row. "answered" belongs to a question of the agent: the step
neither ran nor was refused, and the note holds the answer (agent/records/PLAN.md D35)."""


SESSION_ENDED_NOTE = "the session ended before anybody answered"
"""Note of an escalation that was still open when its session ended (`SessionStore.end`)."""

HISTORY_TURNS = (
    b"t.number, t.user_inputs, t.steps, t.answer, t.narrated_answer, t.narrated,"
    b" t.started_at, t.ended_at, t.prompt_uuid, t.last_entry_uuid"
)
"""The columns of a turn that a replay reads (`load_history`), in the order of
`turn_record`."""

HISTORY_STEPS = (
    b"st.seq, st.turn, st.agent_id, st.tool_use_id, st.tool_name, st.tool_input, st.decision,"
    b" st.reason, st.summary, st.result_summary, st.created_at, st.judged"
)
"""The columns of a step that a replay reads (`load_history`), in the order of `StoredStep`'s
construction there."""

NUL_SIGN = "␀"
"""What a NUL character is stored as (the sign ␀). PostgreSQL holds no NUL in `text` or
`jsonb`: a write with one fails. A step would then be missing in the history, and an escalation
that cannot be recorded is denied. A tool input, a file's content or a diff can hold one (a
binary file in a commit)."""


def storable(value: Any) -> Any:
    """Return a value with every NUL character replaced by `NUL_SIGN`, for the database.

    Args:
        value: A JSON-like value: a string, or dicts, lists and tuples of such values, with
            anything else inside.

    Returns:
        The same structure (a tuple becomes a list). Strings, dict keys included, have their
        NUL characters replaced; every other value is returned as it is.
    """
    if isinstance(value, str):
        return value.replace("\x00", NUL_SIGN) if "\x00" in value else value
    if isinstance(value, Mapping):
        return {storable(key): storable(item) for key, item in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, (list, tuple)):
        return [storable(item) for item in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def json_text(value: Any) -> str:
    """Serialize a value for a `jsonb` column, without NUL characters (`storable`).

    Args:
        value: A JSON-like value; an object JSON does not know is stored as its `str`.

    Returns:
        The JSON text.
    """
    return json.dumps(storable(value), default=lambda item: storable(str(item)))


class WaitingMessage(BaseModel):
    """A chat message for the main agent that it has not read yet, as the store keeps it."""

    text: str
    images: list[ChatImage] = []


WAITING_MESSAGES = TypeAdapter(list[WaitingMessage])
"""Checks the value of `sessions.queued_messages`."""


@dataclass(frozen=True)
class SessionIdentity:
    """Where and by whom a session runs (`sessions` and `hosts` rows).

    `project` is the name of a `projects` row; a name that no row matches, and None, leave
    `sessions.project_id` empty.
    """

    hostname: str
    os_user: str
    directory: str
    pid: int
    os: str = ""
    git_commit: str | None = None
    project: str | None = None
    model: str | None = None
    effort: str | None = None
    """Reasoning effort of the coding agent in this run; None for the harness default."""
    harness: str = "claude"
    """Coding harness adapter name for this session (migration 0015)."""
    machine: str = ""
    """In which process table the session runs (`calu.machine.Machine.text`); "" records
    none, and `calu sessions` then judges such a session by its host name alone."""


@dataclass(frozen=True)
class StepRow:
    """A tool call as it is recorded when it arrives, before it is decided."""

    seq: int
    """Position of the step in the session, counted from 1."""
    tool_name: str
    tool_input: dict[str, Any]
    turn: int | None = None
    agent_id: str | None = None
    tool_use_id: str | None = None
    git_commit: str | None = None


@dataclass(frozen=True)
class StepDecision:
    """The outcome of checking one tool call.

    `decision` is "pass", "allow", "deny" or "escalate". `rules_outcome` says what the allow and
    deny lists found ("deny", "allow" or "unlisted"); `reason` and `summary` come from the
    checker or the rules, `narration` is Claude's thinking and text before the call in indirect
    speech.
    `judged` is False for a "pass" that nobody judged, because the level without checkers
    skipped the check (`calu.gate.Decided.judged`).
    """

    decision: str
    reason: str = ""
    summary: str = ""
    narration: str = ""
    rules_outcome: str | None = None
    judged: bool = True


@dataclass(frozen=True)
class CheckerRun:
    """One model call of a checker, for cost and quality statistics (`checker_runs`)."""

    checker_name: str
    checker_version: int
    model: str
    decision: str
    reason: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class Escalation:
    """The state of an escalation row, as the waiting session reads it."""

    id: int
    state: EscalationState
    note: str = ""
    resolved_by: str | None = None

    @property
    def open(self) -> bool:
        """Tell whether the escalation still waits for a decision.

        Returns:
            True while the state is "open".
        """
        return self.state == "open"

    @property
    def answered(self) -> bool:
        """Tell whether this was a question of the agent that a human answered.

        Returns:
            True if the state is "answered"; `note` then holds the answer (D35).
        """
        return self.state == "answered"

    @property
    def allowed(self) -> bool:
        """Tell whether an operator or a client of the session allowed the step.

        Returns:
            True only for state "allowed"; "denied" and "cancelled" are denials.
        """
        return self.state == "allowed"


class SessionStore(Protocol):
    """Where a session records what it does. See the module docstring.

    Every method that asks the database may raise `psycopg.Error`, and `TimeoutError` when a
    statement takes longer than the connection's bound (`calu.db.Db`); the in-memory store
    raises neither. The session makes most calls through `calu.recorder.Recorder`, which reports
    a failed call as a `log` error and counts it. A failed `heartbeat` is only logged as a
    warning and not counted. A single failure is tolerated, because a network hiccup must not
    end an overnight run. `config.store_failures_before_stop` failures in a row stop the
    session, because a session that nobody can watch or unblock should give the machine back
    (agent/records/PLAN.md D59). The count resets on the next call that works.
    """

    session_id: str | None
    """Id of the `sessions` row, set by `start`."""

    async def start(self, identity: SessionIdentity) -> str:
        """Create the host and session rows; the session starts in state "starting".

        A store whose process already told it where it listens (`set_address`) records that
        address in the new row as well: a session that a client stopped and started again
        is a new row of the same process.

        Args:
            identity: Where the session runs.

        Returns:
            The id of the new session row (also in `session_id`).
        """
        ...

    async def set_state(self, state: State) -> None:
        """Record the current state and the time it was entered.

        Args:
            state: The new state.
        """
        ...

    async def set_conversation(self, conversation_id: str, model: str | None = None) -> None:
        """Record the conversation id (and model) once it is known.

        Args:
            conversation_id: The id Claude Code reports.
            model: The Claude model of the session, or None to leave it unchanged.
        """
        ...

    async def keep_name(self) -> None:
        """Take over the name of the conversation, if this session continues one and has none.

        Each run of a conversation has a row of its own. The name is that of its newest run with
        one; to take a name away takes it from all of them (`herd.rename_session`).
        """
        ...

    async def set_fork_origin(self, conversation_id: str, before_turn: int | None) -> None:
        """Record that this session is a fork, and of which conversation.

        Args:
            conversation_id: The id of the conversation that was copied.
            before_turn: The first turn the fork dropped, or None if it kept all of them.
        """
        ...

    async def set_address(self, address: str) -> None:
        """Record where this session process listens for clients (agent/records/PLAN.md D29).

        Args:
            address: "ws://host:port" or a Unix socket path.
        """
        ...

    async def add_agent(self, agent_id: str, parent_agent_id: str | None = None) -> None:
        """Record a subagent of this session and which agent started it.

        Called when the Agent tool call that starts the subagent is seen, so the hierarchy is
        known before the subagent's own steps arrive. Calling it again for the same agent keeps
        the first parent.

        Args:
            agent_id: Id of the Agent tool call that starts the subagent.
            parent_agent_id: The agent that made that call; None means the main agent.
        """
        ...

    async def update_agents(self, agents: Sequence[AgentInfo]) -> None:
        """Record what is known about the subagents of this session.

        Args:
            agents: The session's subagents as the runner reports them; a status other than
                "running" also sets `ended_at`.
        """
        ...

    async def note_setting_change(
        self, setting: str, old: dict[str, Any], new: dict[str, Any], actor: str
    ) -> None:
        """Record that a setting of this running session changed, and who asked for it.

        This is for the audit log and does not change the session's behaviour. An operator reading
        the history afterwards must be able to see a change that weakens the session (D43).
        Examples are `auto_escalate.set` (agent/records/PLAN.md D42), a switch of the permission
        mode and a change of the conversation's own settings. Changes of the project's
        configuration are logged by database triggers instead; this is for the ones that live in
        the process.

        Args:
            setting: Which setting changed: "auto_escalate", "permission_mode" or
                "conversation:<key>".
            old: Its value before the change, as a JSON object.
            new: Its value after the change, as a JSON object.
            actor: Who asked for it: the name of the client, or a text that begins with
                "session:" for a change that no client asked for (reloaded settings, a
                permission mode that Claude Code refused).
        """
        ...

    async def heartbeat(self) -> None:
        """Record that this session's process is still running (agent/records/PLAN.md D56).

        Called on an interval while the session lives. A reader compares `sessions.last_seen`
        with the current time to tell a working session from one whose process is gone, because
        a killed process cannot set its own state. Only a reader in the same process table can
        also look up the recorded pid (`calu.machine`).

        Errors are the caller's to handle; a session whose heartbeat fails is still a session,
        so `calu run` logs the failure rather than stopping.
        """
        ...

    async def end(self, state: State) -> None:
        """Record the end of the session, close its escalations and revoke its client tokens.

        An escalation that is still open when the session ends is recorded as cancelled:
        nobody waits for the answer any more, and no row may stay open for a session that is
        gone. The session cancels its escalations itself before it ends; this call also covers
        the ones whose cancellation was not written.

        Every client token belongs to one session (`client_tokens.session_id`), so when the
        session ends none of them can ever authenticate anything again. Marking them revoked
        keeps `calu token list` truthful: a row that says "valid" for a session whose process
        is gone invites a user to hand that token out (agent/records/PLAN.md D108).

        Args:
            state: The final state, "stopped" or "failed".
        """
        ...

    async def add_step(self, step: StepRow) -> int:
        """Record a tool call that is about to be checked.

        Args:
            step: The tool call.

        Returns:
            The id of the new `steps` row.
        """
        ...

    async def decide_step(self, step_id: int, decision: StepDecision) -> None:
        """Record the decision about a step.

        Args:
            step_id: Id from `add_step`.
            decision: What was decided and why.
        """
        ...

    async def finish_step(self, step_id: int, result_summary: str = "") -> None:
        """Record that a step has run.

        Args:
            step_id: Id from `add_step`.
            result_summary: Short description of the result ("" if none).
        """
        ...

    async def record_changes(
        self,
        step_id: int,
        before: str,
        after: str,
        paths: Sequence[str],
        undeclared: Sequence[str] = (),
        overlapping: bool = False,
    ) -> None:
        """Record what a step wrote, as the optional snapshot measured it.

        See agent/records/PLAN.md D31.

        Args:
            step_id: Id from `add_step`.
            before: Git tree of the project directory before the step.
            after: Git tree after it.
            paths: The paths that changed, project-relative.
            undeclared: Those of them that the checker's summary did not mention — the honesty
                signal, which is a hint for a human, not a verdict.
            overlapping: True if another tool call ran inside the same window, so the paths
                cannot be attributed to this step alone.
        """
        ...

    async def add_checker_run(self, step_id: int, run: CheckerRun) -> None:
        """Record one checker model call.

        Args:
            step_id: Id from `add_step`.
            run: The call and its result.
        """
        ...

    async def save_turn(self, turn: TurnRecord) -> None:
        """Store a turn, replacing an earlier version of the same turn.

        The session calls it when a turn starts (the user's input, no end time), so that a
        conversation is listed from its first input on, and again when the turn ends.

        Args:
            turn: The turn record; `turn.index` is its number in the session.
        """
        ...

    async def mark_folded(self, up_to_index: int) -> None:
        """Mark the turns up to `up_to_index` as folded into the chat summary.

        Args:
            up_to_index: Number of the newest folded turn.
        """
        ...

    async def save_summary(self, summary: str, covered_turns: int) -> None:
        """Store the chat summary of this session.

        Args:
            summary: The summary text.
            covered_turns: Number of the newest turn it covers.
        """
        ...

    async def load_summary(self) -> str:
        """Read the chat summary of this session back from the database.

        A session reads it again after a `config_changed` notification, because an operator may have
        corrected it (agent/records/PLAN.md D40): the summary is part of what steers the checkers.

        Returns:
            The stored summary, or "" if this session has none.
        """
        ...

    async def load_previous(self, conversation_id: str) -> tuple[list[TurnRecord], str]:
        """Load the context of an earlier calu session that ran the same Claude session.

        Args:
            conversation_id: The conversation id that is resumed.

        Returns:
            Its turns (oldest first, unfolded ones only) and its chat summary; `([], "")` if no
            other session ran that Claude session.
        """
        ...

    async def recent_sessions(self, directory: str, limit: int = 20) -> list[SessionSummary]:
        """List the stored sessions of one project directory, newest first.

        Args:
            directory: The project directory (`SessionIdentity.directory`).
            limit: Maximum number of sessions returned.

        Returns:
            The sessions, newest first, each with its first user input (for a client's "resume"
            list).
        """
        ...

    async def add_comment(self, comment: Comment, turn: int | None = None) -> int:
        """Record a comment that a user made on a selection and that Claude received.

        Args:
            comment: The comment as it was relayed to Claude.
            turn: Number of the turn it was sent in, or None.

        Returns:
            The id of the new `comments` row.
        """
        ...

    async def add_client_token(self, token_sha256: str, address: str) -> int:
        """Record the hash of a client token of this session (45923e43:agent/records/PLAN.md §5).

        The token itself is never stored: a client sends it, and the session compares the hash.

        Args:
            token_sha256: SHA-256 of the token (`calu.tokens.token_hash`).
            address: The address clients connect to, e.g. "ws://127.0.0.1:8765".

        Returns:
            The id of the new `client_tokens` row.
        """
        ...

    async def client_token_ok(self, token_sha256: str) -> bool:
        """Tell whether a hash belongs to a non-revoked client token of this session (D30).

        A session accepts every token an operator minted for it, not only the one it printed.
        A stored token (an editor's ACP adapter, a local command, a remote interface) then
        survives a restart of the session and can be revoked on its own.

        Args:
            token_sha256: SHA-256 of the token a client sent (`calu.tokens.token_hash`).

        Returns:
            True if this session has a non-revoked token with that hash.
        """
        ...

    async def load_history(
        self, conversation_id: str | None = None, limit: int = 500
    ) -> SessionHistoryResult:
        """Read the recorded conversation of a session, for a client that joins late.

        Args:
            conversation_id: Which session; None is this one.
            limit: Maximum number of steps returned (the newest ones).

        Returns:
            Its turns, steps and chat summary, oldest first; empty fields for a session that
            the database does not know. For a fork, also the turns and steps it inherited.
        """
        ...

    async def conversation_origins(self, conversation_id: str) -> list[str]:
        """Name the conversations a conversation was forked from, nearest first.

        Args:
            conversation_id: The conversation.

        Returns:
            The conversation id of its origin, of the origin's origin and so on; empty for
            a conversation that is no fork.
        """
        ...

    async def highest_turn(self, conversation_id: str) -> int:
        """Return the highest turn number recorded for a conversation.

        Args:
            conversation_id: The conversation.

        Returns:
            The highest number among the turns of every session row of the conversation,
            folded or not; 0 if it has none.
        """
        ...

    async def set_model(self, model: str | None) -> None:
        """Record the model the running session changed to (`model.set`).

        Args:
            model: The new model; None for Claude Code's default model.
        """
        ...

    async def set_conversation_settings(self, settings: Mapping[str, str]) -> None:
        """Record the settings the conversation holds itself (`calu.conversation_settings`).

        Args:
            settings: All of them, key -> value; they replace what the row held.
        """
        ...

    async def conversation_settings(self, conversation_id: str) -> object:
        """Return the settings of a conversation's newest run, as stored.

        Needs no `start`: a session asks before its new row exists.

        Args:
            conversation_id: The conversation.

        Returns:
            The stored JSON value (`calu.conversation_settings.parse` checks it); None when
            the conversation has no row.
        """
        ...

    async def set_queued_messages(self, messages: Sequence[WaitingMessage]) -> bool:
        """Record the chat messages that the main agent has not read yet.

        Args:
            messages: All of them, oldest first; they replace what the row held.

        Returns:
            True if they were recorded; False if the store has no place for them (a database
            without migration 0024).
        """
        ...

    async def queued_messages(self, conversation_id: str) -> list[WaitingMessage]:
        """Return the messages a conversation's agent had not read when its last run ended.

        Needs no `start`: a session asks before its new row exists.

        Args:
            conversation_id: The conversation.

        Returns:
            What the newest run that recorded a list recorded last, oldest first. Empty if no
            run recorded one or the store has no place for them.
        """
        ...

    async def last_run_settings(self, conversation_id: str) -> tuple[str | None, str | None]:
        """Return the model and the effort of the newest run of a conversation.

        Needs no `start`: a session asks before its new row exists.

        Args:
            conversation_id: The conversation.

        Returns:
            (model, effort) of the newest `sessions` row of the conversation. Each is None
            when the row recorded none (Claude Code's default, or a row from before the effort
            was stored); both are None when the conversation has no row.
        """
        ...

    async def last_run_harness(self, conversation_id: str) -> str | None:
        """Return the harness a conversation ran on last.

        Needs no `start`, like `last_run_settings`.

        Args:
            conversation_id: The conversation.

        Returns:
            `sessions.harness` of its newest row; None when the conversation has no row.
        """
        ...

    async def open_escalation(
        self, reason: str, context: dict[str, Any], step_id: int | None = None
    ) -> int:
        """Record an escalation that waits for a human.

        Args:
            reason: Why the step needs a decision.
            context: Everything an operator needs to decide (rendered step, checker output,
                recent turns); stored as JSON.
            step_id: Id of the step from `add_step`, or None if the escalation has no step.

        Returns:
            The id of the new `escalations` row.
        """
        ...

    async def escalation(self, escalation_id: int) -> Escalation:
        """Read the current state of an escalation.

        Args:
            escalation_id: Id from `open_escalation`.

        Returns:
            The row's state, note and resolver.
        """
        ...

    async def close_escalation(self, escalation_id: int, note: str = "") -> None:
        """Cancel an escalation that is still open (a cancelled escalation is a denial).

        Does nothing if the escalation was already resolved. A cancellation is not a decision:
        it records that nobody decided (the session stopped, the turn was interrupted, the wait
        timed out).

        Args:
            escalation_id: Id from `open_escalation`.
            note: Why it was cancelled.
        """
        ...

    async def decide_escalation(
        self,
        escalation_id: int,
        allow: bool,
        note: str = "",
        actor: str = "",
        answered: bool = False,
        token_sha256: str | None = None,
    ) -> bool:
        """Record the decision of a client of this session (agent/records/PLAN.md D28).

        Args:
            escalation_id: Id from `open_escalation`.
            allow: Whether the step may run.
            note: The human's note, which Claude receives with a denial, or the answer to a
                question of the agent.
            actor: Name of the client that decided, for the record.
            answered: True if this was a question of the agent and `note` holds its answer
                (agent/records/PLAN.md D35); the row is then recorded as "answered", because the
                step neither ran nor was refused.
            token_sha256: SHA-256 of the token the deciding client authenticated with. The
                database records the decision only for a non-revoked token of this session.
                None uses the hash of the last token this store minted
                (`add_client_token`); if it minted none, the hash of the first token it saw
                accepted (`client_token_ok`).

        Returns:
            True if the escalation was open and is now resolved; False if it was already
            resolved or this session may not decide it.
        """
        ...

    async def escalation_context(self, escalation_id: int) -> EscalationContextResult | None:
        """Read what the checker saw and said when it escalated a step.

        Args:
            escalation_id: Id from `open_escalation`.

        Returns:
            The stored context with the checker runs of the step, or None if no escalation has
            that id.
        """
        ...

    async def trusted_among(
        self, commit_ids: Sequence[str], tree_ids: Sequence[str]
    ) -> tuple[Mapping[str, TrustSource], Mapping[str, TrustSource]]:
        """Tell which of some commit ids and tree ids are trusted, and by which source.

        The session passes HEAD and its ancestors to find its baseline
        (`calu.honesty.find_baseline`), which applies `honesty.sufficient_trust`.

        Args:
            commit_ids: Commit ids to look up.
            tree_ids: Tree ids to look up.

        Returns:
            (commit id -> source for the trusted ones among `commit_ids`; tree id -> the
            strongest source among the trusted commits that record it, for the ones among
            `tree_ids`).
        """
        ...

    async def certify_commit(
        self, commit_id: str, tree_id: str, method: TrustSource, by: str, note: str = ""
    ) -> bool:
        """Record a commit as trusted, with the source of the trust.

        This is the only way a session adds a trusted commit. The session decides from its
        own computed honesty state whether to call it and with which source
        (`HonestyState.certification`); a model's answer alone is never the reason. A stronger
        source replaces a weaker one for the same commit, never the other way round.

        Args:
            commit_id: The full commit id.
            tree_id: The id of the tree the commit records.
            method: "check" or "review" for a commit the session made in a clean state (the
                weakest source among the verifications of its changes), "user" when a person
                asked for it through a client.
            by: Who certified it: the client's name for "user", a name of the session
                otherwise.
            note: An optional note.

        Returns:
            True if the commit was recorded or its record was strengthened; False if a record
            of the same or a stronger source exists.
        """
        ...

    async def trusted_file_sources(
        self, hashes: Sequence[str] | None = None
    ) -> Mapping[str, TrustSource]:
        """Read the source of stored file contents (`HonestyState.trusted_hashes`).

        Args:
            hashes: The SHA-256 values to look up; None reads every stored content.

        Returns:
            SHA-256 -> source. A file with such a content counts as verified wherever it
            lies, if the source is sufficient under `honesty.sufficient_trust`.
        """
        ...

    async def trust_file(
        self, content_sha256: str, path: str, method: TrustSource, by: str, note: str = ""
    ) -> bool:
        """Record a verified file content, with the source of the trust.

        The session calls it with "check" for the content an edit check verified, with
        "review" for a content an honesty review verified, and with "user" when a person asked
        for it through a client. A stronger source replaces a weaker one for the same content,
        never the other way round.

        Args:
            content_sha256: SHA-256 of the file's content.
            path: Where the file is, as a hint for people.
            method: The source of the trust.
            by: The client's name for "user", a name of the session otherwise.
            note: An optional note.

        Returns:
            True if the hash was recorded or its record was strengthened; False if a record
            of the same or a stronger source exists.
        """
        ...

    async def open_honesty(self, checkout: str) -> dict[int, OpenItem]:
        """Read the open marks and units to judge again that sessions left in a checkout.

        Args:
            checkout: "<host name>:<root directory>".

        Returns:
            Row id -> item, oldest first.
        """
        ...

    async def change_open_honesty(
        self, checkout: str, added: Sequence[OpenItem], settled: Collection[int]
    ) -> list[int]:
        """Store new open items of a checkout and delete the settled ones.

        Args:
            checkout: "<host name>:<root directory>".
            added: The items to store.
            settled: The row ids to delete.

        Returns:
            The row ids of `added`, in their order.
        """
        ...

    async def tool_definitions(self, checkout: str, harness: str) -> dict[str, ToolDefinition]:
        """Read what the tools of an agent say about themselves in a checkout.

        Args:
            checkout: "<host name>:<root directory>".
            harness: The agent's name, e.g. "claude".

        Returns:
            Definitions by tool name; only those read within `calu.store.tools.MAX_AGE`.
        """
        ...

    async def store_tool_definitions(
        self, checkout: str, harness: str, definitions: Mapping[str, ToolDefinition]
    ) -> None:
        """Store what tools say about themselves; an older definition of a tool is replaced.

        Args:
            checkout: "<host name>:<root directory>".
            harness: The agent's name, e.g. "claude".
            definitions: The definitions by tool name.
        """
        ...

    async def distrust_file(self, content_sha256: str, by: str) -> bool:
        """Withdraw the stored trust of a file content that was found dishonest.

        The session calls it for the present content of a file on which a checker or an
        honesty review opened a mark. Only a record of the source "check" or "review" is
        removed; a person's record stays.

        Args:
            content_sha256: SHA-256 of the file's content.
            by: A name of the session, for the audit log.

        Returns:
            True if a record was removed; False if there is none or a person recorded it.
        """
        ...


class DatabaseSessionStore:
    """`SessionStore` on a PostgreSQL connection with the rights of the user login (`calu_admin`).

    The connection is opened by `calu run` before the credentials are wiped and stays open for
    the whole session; the store does not close it. Steps of the main agent and of subagents are
    checked at the same time, so every statement goes through `Db`, which serializes them.

    A method that writes or reads this session's own rows raises RuntimeError before `start`;
    only `load_history` without a conversation returns an empty result then.
    The methods that look up a conversation, a directory or the stored trust, and those that find
    their row by the id of a step or an escalation, do not check for it. `decide_escalation` does
    once it has a token hash, because it resolves only escalations of this session.
    `load_previous` belongs after `start`: it copies a summary it finds into this session's row.
    """

    def __init__(self, db: Db) -> None:
        """Create a store on a shared connection.

        Args:
            db: The session's connection (`calu.db.Db`); several tasks may use it, and the
                store does not close it.
        """
        self._db = db
        self.session_id: str | None = None
        self._token_hash: str | None = None
        # The key that proves to the database which session this connection is
        # (`calu_current_session`). It exists in this process's memory only; the database
        # holds its SHA-256.
        self._session_key = secrets.token_urlsafe(32)
        self._address = ""
        """Where this process listens for clients, as `set_address` was last told; "" if it
        was never told. `start` writes it into every later session row of this store."""
        # A connection setting does not survive its connection, so a replacement connection
        # is bound to the session again before `Db` uses it.
        db.on_connect(self._bind)

    async def _bind(self, conn: psycopg.AsyncConnection) -> None:
        """Prove to the database which session a connection is.

        Sets `calu.session_id` and `calu.session_key` for the lifetime of the connection. The
        database function `calu_current_session` returns the session if the hash of the key
        matches the stored one. `calu_certify_commit` and `calu_trust_file` record that session,
        and accept the methods "review" and "check" only from one; `calu_distrust_file` raises
        without one. The binding does not limit which rows the connection reaches: the policies
        of `calu_admin` allow every row (agent/records/PLAN.md D265). Does nothing before `start`
        created the row.

        Args:
            conn: The raw connection: the one `start` holds, or a replacement that `Db` opened
                after the previous one was lost.

        Raises:
            psycopg.Error: On database errors.
        """
        if self.session_id is None:
            return
        # `false` makes a setting last for the connection, not the transaction.
        await conn.execute(
            b"SELECT set_config('calu.session_id', %s, false),"
            b" set_config('calu.session_key', %s, false)",
            (self.session_id, self._session_key),
        )

    async def start(self, identity: SessionIdentity) -> str:
        """Create the host and session rows (see `SessionStore.start`).

        Side effects: registers the SHA-256 of this store's session key with the new row and
        binds the connection to the row (`_bind`); writes the address of an earlier
        `set_address` and the identity's effort into the new row.

        Args:
            identity: Where the session runs.

        Returns:
            The id of the new session row.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If the server returns no row for an insert.
        """
        async with self._db.exclusive() as conn:
            cur = await conn.execute(
                b"INSERT INTO hosts (hostname, os) VALUES (%s, %s)"
                b" ON CONFLICT (hostname) DO UPDATE SET os = excluded.os, last_seen = now()"
                b" RETURNING id",
                (identity.hostname, identity.os),
            )
            host = await cur.fetchone()
            if host is None:
                raise RuntimeError("the hosts row was not created")
            project_id = None
            if identity.project is not None:
                cur = await conn.execute(
                    b"SELECT id FROM projects WHERE name = %s", (identity.project,)
                )
                row = await cur.fetchone()
                project_id = row[0] if row else None
            # Through the function, not with a plain INSERT: it runs as the owner, stores the
            # hash of the session key in `session_keys` together with the new row and hands
            # the id back (agent/records/PLAN.md D49).
            cur = await conn.execute(
                b"SELECT calu_start_session(%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    project_id,
                    host[0],
                    identity.os_user,
                    identity.directory,
                    identity.git_commit,
                    identity.pid,
                    identity.model,
                    hashlib.sha256(self._session_key.encode()).hexdigest(),
                    identity.machine,
                ),
            )
            row = await cur.fetchone()
            if row is None or row[0] is None:
                raise RuntimeError("the sessions row was not created")
            # From here on the database knows this connection as this session (`_bind`).
            self.session_id = str(row[0])
            await self._bind(conn)
            if self._address:
                # A later run of the same process (a client stopped and started the session)
                # listens where the first one did; without the address in its new row,
                # `calu attach` and the lists of sessions would not find it.
                await conn.execute(
                    b"UPDATE sessions SET address = %s WHERE id = %s",
                    (self._address, self.session_id),
                )
            if identity.effort is not None:
                # `calu_start_session` takes no effort (it predates migration 0005).
                await conn.execute(
                    b"UPDATE sessions SET effort = %s WHERE id = %s",
                    (identity.effort, self.session_id),
                )
            if identity.harness and identity.harness != "claude":
                # `sessions.harness` defaults to 'claude' (migration 0015), so skip the
                # extra round-trip on the common path.
                await conn.execute(
                    b"UPDATE sessions SET harness = %s WHERE id = %s",
                    (identity.harness, self.session_id),
                )
        return self.session_id

    async def heartbeat(self) -> None:
        """Stamp `last_seen` on this session's row (see `SessionStore.heartbeat`).

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET last_seen = now() WHERE id = %s", (self._require_session(),)
        )

    async def set_state(self, state: State) -> None:
        """Record the current state (see `SessionStore.set_state`).

        Args:
            state: The new state.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET state = %s, state_since = now() WHERE id = %s",
            (state, self._require_session()),
        )

    async def set_conversation(self, conversation_id: str, model: str | None = None) -> None:
        """Record the conversation id (see `SessionStore.set_conversation`).

        Args:
            conversation_id: The id Claude Code reports.
            model: The Claude model, or None to leave it unchanged.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET conversation_id = %s, model = coalesce(%s, model) WHERE id = %s",
            (conversation_id, model, self._require_session()),
        )

    async def keep_name(self) -> None:
        """Give this session the name of its conversation (see `SessionStore.keep_name`).

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions s SET name = p.name FROM sessions p"
            " WHERE s.id = %s AND s.name = '' AND p.id = ("
            "  SELECT id FROM sessions WHERE conversation_id = s.conversation_id AND name <> ''"
            "   ORDER BY started_at DESC LIMIT 1)",
            (self._require_session(),),
        )

    async def set_fork_origin(self, conversation_id: str, before_turn: int | None) -> None:
        """Record what this session is a fork of (see `SessionStore.set_fork_origin`).

        Args:
            conversation_id: The id of the conversation that was copied.
            before_turn: The first turn the fork dropped, or None.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET forked_from = %s, forked_before_turn = %s WHERE id = %s",
            (conversation_id, before_turn, self._require_session()),
        )

    async def note_setting_change(
        self, setting: str, old: dict[str, Any], new: dict[str, Any], actor: str
    ) -> None:
        """Write an audit entry for a changed session setting (see `SessionStore`).

        Args:
            setting: Which setting changed, e.g. "auto_escalate".
            old: Its value before the change.
            new: Its value after the change.
            actor: Who asked for it.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "SELECT calu_session_setting_change(%s::uuid, %s, %s::jsonb, %s::jsonb, %s)",
            (self._require_session(), setting, json_text(old), json_text(new), actor),
        )

    async def set_address(self, address: str) -> None:
        """Record where the session listens (see `SessionStore.set_address`).

        Args:
            address: "ws://host:port" or a Unix socket path.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET address = %s WHERE id = %s", (address, self._require_session())
        )
        self._address = address

    async def add_agent(self, agent_id: str, parent_agent_id: str | None = None) -> None:
        """Record a subagent and its parent (see `SessionStore.add_agent`).

        Args:
            agent_id: Id of the Agent tool call that starts the subagent.
            parent_agent_id: The agent that made that call; None means the main agent.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "INSERT INTO agents (session_id, agent_id, parent_agent_id) VALUES (%s, %s, %s)"
            " ON CONFLICT (session_id, agent_id) DO NOTHING",
            (self._require_session(), agent_id, parent_agent_id),
        )

    async def update_agents(self, agents: Sequence[AgentInfo]) -> None:
        """Record what is known about the subagents (see `SessionStore.update_agents`).

        Args:
            agents: The session's subagents as the runner reports them.

        Raises:
            psycopg.Error: On database errors.
        """
        session_id = self._require_session()
        async with self._db.exclusive() as conn:
            for agent in agents:
                await conn.execute(
                    b"INSERT INTO agents (session_id, agent_id, sdk_agent_id, description,"
                    b" subagent_type, background, status, ended_at)"
                    b" VALUES (%s, %s, %s, %s, %s, %s, %s,"
                    b"         CASE WHEN %s = 'running' THEN NULL ELSE now() END)"
                    b" ON CONFLICT (session_id, agent_id) DO UPDATE SET"
                    b" sdk_agent_id = excluded.sdk_agent_id,"
                    b" description = excluded.description,"
                    b" subagent_type = excluded.subagent_type,"
                    b" background = excluded.background,"
                    b" status = excluded.status,"
                    b" ended_at = coalesce(agents.ended_at, excluded.ended_at)",
                    (
                        session_id,
                        agent.agent_id,
                        agent.sdk_agent_id,
                        storable(agent.description),
                        agent.subagent_type,
                        agent.background,
                        agent.status,
                        agent.status,
                    ),
                )

    async def end(self, state: State) -> None:
        """Record the end of the session, close its open escalations and revoke its tokens.

        See `SessionStore.end`. The three writes are independent: each is attempted even when
        an earlier one failed, so one failed statement does not leave the other two undone.

        Args:
            state: The final state.

        Raises:
            psycopg.Error: On database errors (the first one, after all three were attempted).
            TimeoutError: If a statement takes longer than the connection's bound.
        """
        session_id = self._require_session()
        statements: list[tuple[str, tuple[Any, ...]]] = [
            (
                "UPDATE sessions SET state = %s, state_since = now(), ended_at = now()"
                " WHERE id = %s",
                (state, session_id),
            ),
            # The functions touch only what is still open or not yet revoked, so what an
            # operator decided or revoked before stays as it is (D30).
            ("SELECT calu_close_session_escalations(%s, %s)", (session_id, SESSION_ENDED_NOTE)),
            ("SELECT calu_revoke_session_tokens(%s)", (session_id,)),
        ]
        first: psycopg.Error | TimeoutError | None = None
        for statement, params in statements:
            try:
                await self._db.execute(statement, params)
            except (psycopg.Error, TimeoutError) as exc:
                first = first or exc
        if first is not None:
            raise first

    async def add_step(self, step: StepRow) -> int:
        """Record a tool call (see `SessionStore.add_step`).

        Args:
            step: The tool call.

        Returns:
            The id of the new row.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If the server returns no row for the insert.
        """
        return await self._db.scalar(
            "INSERT INTO steps"
            " (session_id, turn, seq, agent_id, tool_use_id, tool_name, tool_input, git_commit)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                self._require_session(),
                step.turn,
                step.seq,
                step.agent_id,
                step.tool_use_id,
                step.tool_name,
                json_text(step.tool_input),
                step.git_commit,
            ),
        )

    async def decide_step(self, step_id: int, decision: StepDecision) -> None:
        """Record the decision about a step (see `SessionStore.decide_step`).

        Args:
            step_id: Id from `add_step`.
            decision: What was decided and why.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE steps SET rules_outcome = %s, decision = %s, reason = %s, summary = %s,"
            " narration = %s, judged = %s, decided_at = now() WHERE id = %s",
            (
                decision.rules_outcome,
                decision.decision,
                storable(decision.reason),
                storable(decision.summary),
                storable(decision.narration),
                decision.judged,
                step_id,
            ),
        )

    async def finish_step(self, step_id: int, result_summary: str = "") -> None:
        """Record that a step has run (see `SessionStore.finish_step`).

        Args:
            step_id: Id from `add_step`.
            result_summary: Short description of the result.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE steps SET result_summary = %s, finished_at = now() WHERE id = %s",
            (storable(result_summary), step_id),
        )

    async def record_changes(
        self,
        step_id: int,
        before: str,
        after: str,
        paths: Sequence[str],
        undeclared: Sequence[str] = (),
        overlapping: bool = False,
    ) -> None:
        """Record a step's write set (see `SessionStore.record_changes`).

        Args:
            step_id: Id from `add_step`.
            before: Git tree before the step.
            after: Git tree after it.
            paths: The paths that changed.
            undeclared: The paths the checker's summary did not mention.
            overlapping: Whether another call ran in the same window.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE steps SET snapshot_before = %s, snapshot_after = %s, wrote = %s WHERE id = %s",
            (
                before,
                after,
                json_text(
                    {
                        "paths": list(paths),
                        "undeclared": list(undeclared),
                        "overlapping": overlapping,
                    }
                ),
                step_id,
            ),
        )

    async def add_checker_run(self, step_id: int, run: CheckerRun) -> None:
        """Record one checker model call (see `SessionStore.add_checker_run`).

        Args:
            step_id: Id from `add_step`.
            run: The call and its result.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "INSERT INTO checker_runs (step_id, checker_name, checker_version, model, decision,"
            " reason, input_tokens, output_tokens, cache_read_tokens, duration_ms)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                step_id,
                run.checker_name,
                run.checker_version,
                run.model,
                run.decision,
                storable(run.reason),
                run.input_tokens,
                run.output_tokens,
                run.cache_read_tokens,
                run.duration_ms,
            ),
        )

    async def save_turn(self, turn: TurnRecord) -> None:
        """Store a started or finished turn (see `SessionStore.save_turn`).

        Args:
            turn: The turn record.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "INSERT INTO turns (session_id, number, user_inputs, steps, answer, narrated_answer,"
            " narrated, started_at, ended_at, prompt_uuid, last_entry_uuid)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (session_id, number) DO UPDATE SET"
            " user_inputs = excluded.user_inputs, steps = excluded.steps,"
            " answer = excluded.answer, narrated_answer = excluded.narrated_answer,"
            " narrated = excluded.narrated, ended_at = excluded.ended_at,"
            " prompt_uuid = excluded.prompt_uuid, last_entry_uuid = excluded.last_entry_uuid",
            (
                self._require_session(),
                turn.index,
                json_text(turn.user_inputs),
                json_text([s.model_dump(mode="json") for s in turn.steps]),
                storable(turn.answer),
                storable(turn.answer_narration),
                turn.narrated,
                turn.started_at,
                turn.ended_at,
                turn.prompt_uuid or None,
                turn.last_entry_uuid or None,
            ),
        )

    async def mark_folded(self, up_to_index: int) -> None:
        """Mark turns as folded (see `SessionStore.mark_folded`).

        Args:
            up_to_index: Number of the newest folded turn.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE turns SET folded = true WHERE session_id = %s AND number <= %s",
            (self._require_session(), up_to_index),
        )

    async def save_summary(self, summary: str, covered_turns: int) -> None:
        """Store the chat summary (see `SessionStore.save_summary`).

        Args:
            summary: The summary text.
            covered_turns: Number of the newest turn it covers.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "INSERT INTO chat_summaries (session_id, summary, covered_turns)"
            " VALUES (%s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET"
            " summary = excluded.summary, covered_turns = excluded.covered_turns,"
            " updated_at = now()",
            (self._require_session(), storable(summary), covered_turns),
        )

    async def load_summary(self) -> str:
        """Read this session's chat summary (see `SessionStore.load_summary`).

        Returns:
            The stored summary, or "" if there is none.

        Raises:
            psycopg.Error: On database errors.
        """
        row = await self._db.one(
            "SELECT summary FROM chat_summaries WHERE session_id = %s::uuid",
            (self._require_session(),),
        )
        return str(row[0]) if row and row[0] else ""

    async def _claim_conversation(
        self, conn: psycopg.AsyncConnection, conversation_id: str
    ) -> None:
        """Record on this session's row which conversation it reads, if it has none yet.

        Reading a conversation spans the `sessions` rows of its earlier runs (a resume or a
        fork continues it under a new row). A session that is about to read a conversation says
        which one, by writing that id to its own row. An operator can see it there: a session
        that claimed a conversation it has no business with stands in the database next to the
        real one, with a different directory. The read itself does not depend on it: the policies
        of `calu_admin` allow every row (agent/records/PLAN.md D265).

        An id that is already recorded is left alone, so this never overwrites what Claude Code
        reported. Does nothing before `start`, when there is no row to write to.

        Args:
            conn: The connection to use (the caller holds the lock).
            conversation_id: The conversation about to be read.

        Raises:
            psycopg.Error: On database errors.
        """
        if self.session_id is None:
            return
        await conn.execute(
            b"UPDATE sessions SET conversation_id = %s"
            b" WHERE id = %s::uuid AND conversation_id IS NULL",
            (conversation_id, self.session_id),
        )

    async def load_previous(self, conversation_id: str) -> tuple[list[TurnRecord], str]:
        """Load the conversation's unfolded turns and its chat summary (see `SessionStore`).

        The state is read from every session of the conversation, not only from the last one,
        because a resume splits it (agent/records/PLAN.md D65): the resumed session saves only the
        turns it runs itself and writes a `chat_summaries` row only when it folds.

        What is read:

        - the summary with the highest `covered_turns` of the conversation, which is the newest
          fold whichever session performed it;
        - every turn of the conversation above that number that is not marked folded, one row
          per turn number, preferring the newest session when two rows carry the same number
          (a fork continues from the same numbers).

        The `covered_turns` bound is what keeps a turn from appearing twice: a turn folded by a
        later session stays unmarked in the session that recorded it, so the flag alone is not
        enough.

        Side effects: the conversation's id is written into this session's
        `sessions` row unless the row has one already (`_claim_conversation`), also when the
        conversation has no other session. A non-empty summary is copied into this session's own
        `chat_summaries` row, with the number of turns it covers, unless the session already has
        one. That makes the row this session reads (`load_summary`) and the row an operator
        corrects (`calu summary --edit`, D40) the same one. The correction then survives the next
        resume, because a tie on `covered_turns` goes to the newer session.

        Args:
            conversation_id: The conversation id that is resumed.

        Returns:
            The unfolded turns (oldest first) and the chat summary ("" when nothing was folded
            yet). Both are empty for a conversation with no other session.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            await self._claim_conversation(conn, conversation_id)
            cur = await conn.execute(
                b"SELECT id FROM calu_conversation_sessions(%s) WHERE id IS DISTINCT FROM %s::uuid",
                (conversation_id, self.session_id),
            )
            others = [row[0] for row in await cur.fetchall()]
            if not others:
                return [], ""
            summary, covered = await self._conversation_summary(conn, others)
            turns = await self._conversation_turns(conn, others, above=covered)
            if summary:
                # Adopt it: from here on this session's own row is the summary it uses, which
                # is the row `load_summary` reads and `calu summary --edit` writes (D40). A
                # correction would otherwise be stored with `covered_turns = 0` and lose
                # against the row it was copied from at the next resume.
                await conn.execute(
                    b"INSERT INTO chat_summaries (session_id, summary, covered_turns)"
                    b" VALUES (%s, %s, %s) ON CONFLICT (session_id) DO NOTHING",
                    (self.session_id, summary, covered),
                )
        return turns, summary

    @staticmethod
    async def _conversation_summary(
        conn: psycopg.AsyncConnection, sessions: list[Any]
    ) -> tuple[str, int]:
        """Read the newest chat summary of a conversation and how far it reaches.

        The newest fold is the one with the highest `covered_turns`, whichever session of the
        conversation performed it (agent/records/PLAN.md D65): a resumed session writes a summary
        row only when it folds, so the row may belong to any of them.

        Args:
            conn: The connection to use (the caller holds the lock).
            sessions: Ids of the conversation's sessions.

        Returns:
            The summary text and the number of the newest turn it covers; `("", 0)` when
            nothing was folded yet.

        Raises:
            psycopg.Error: On database errors.
        """
        cur = await conn.execute(
            b"SELECT c.summary, c.covered_turns FROM chat_summaries c"
            b" JOIN sessions s ON s.id = c.session_id"
            b" WHERE c.session_id = ANY(%s)"
            # The newest session wins a tie. The row a resuming session adopts, and an
            # operator's correction of it (D40), then beats the one it was copied from.
            b" ORDER BY c.covered_turns DESC, s.started_at DESC LIMIT 1",
            (sessions,),
        )
        row = await cur.fetchone()
        return (row[0], row[1]) if row else ("", 0)

    @staticmethod
    async def _conversation_turns(
        conn: psycopg.AsyncConnection,
        sessions: list[Any],
        above: int | None = None,
    ) -> list[TurnRecord]:
        """Read the turns of a conversation, one row per turn number.

        Turn numbers continue across a resume while the rows are spread over the sessions that
        recorded them, so a turn is looked up in all of them. Where two rows carry the same
        number (a fork continues from the numbers it inherited), the newest session wins.

        Args:
            conn: The connection to use (the caller holds the lock).
            sessions: Ids of the conversation's sessions.
            above: Return only unfolded turns above this number, for the checkers' context,
                where everything up to it is in the summary instead (`load_previous`). None
                returns every turn; no caller does that now.

        Returns:
            The selected turns, oldest first, each with its transcript uuids where they were
            recorded: a client finds the turn of a message by `prompt_uuid` (to fork before
            it). A turn that has not ended is included, with `ended_at` None.
            Its row holds the inputs and `prompt_uuid` stored when it started (`save_turn` at
            its first input), no steps and no answer. This covers three cases. The first is
            the running turn of a live session; a client tells it from the replayed events by
            `prompt_uuid`. The second is a turn that waits on a decision while a fork copies
            the conversation; Claude Code's copy of the transcript holds its prompt, so the
            fork's record must hold it too. The third is a turn whose session was cut off.

        Raises:
            psycopg.Error: On database errors.
        """
        condition = b"" if above is None else b" AND NOT t.folded AND t.number > %s"
        # A turn is stored when it starts (its input, nothing else) and again when it ends.
        # The row of a turn that has not ended is part of the conversation: Claude Code's
        # transcript holds its prompt, and a fork made while it runs copies that prompt.
        cur = await conn.execute(
            b"SELECT DISTINCT ON (t.number)"
            b" t.number, t.user_inputs, t.steps, t.answer, t.narrated_answer, t.narrated,"
            b" t.started_at, t.ended_at, t.prompt_uuid, t.last_entry_uuid"
            b" FROM turns t JOIN sessions s ON s.id = t.session_id"
            b" WHERE t.session_id = ANY(%s)" + condition + b" ORDER BY t.number, s.started_at DESC",
            (sessions,) if above is None else (sessions, above),
        )
        return [turn_record(row) for row in await cur.fetchall()]

    async def recent_sessions(self, directory: str, limit: int = 20) -> list[SessionSummary]:
        """List the stored sessions of one directory (see `SessionStore.recent_sessions`).

        Args:
            directory: The project directory.
            limit: Maximum number of sessions returned.

        Returns:
            The sessions, newest first.

        Raises:
            psycopg.Error: On database errors.
        """
        # The function returns the metadata and the first prompt of the other sessions' rows
        # and nothing else of them (agent/records/PLAN.md D49).
        rows = await self._db.all(
            "SELECT id, conversation_id, state, directory, started_at, ended_at, first_input"
            " FROM calu_recent_sessions(%s, %s)",
            (directory, limit),
        )
        return [
            SessionSummary(
                calu_session_id=row[0],
                conversation_id=row[1],
                state=row[2],
                directory=row[3],
                started_at=row[4],
                ended_at=row[5],
                first_input=own_words(row[6] or "")[:200],
            )
            for row in rows
        ]

    async def add_comment(self, comment: Comment, turn: int | None = None) -> int:
        """Record a user comment (see `SessionStore.add_comment`).

        Args:
            comment: The comment as it was relayed to Claude.
            turn: Number of the turn it was sent in, or None.

        Returns:
            The id of the new row.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If the server returns no row for the insert.
        """
        return await self._db.scalar(
            "INSERT INTO comments (session_id, turn, kind, path, start_line, end_line, ref,"
            " comment, content) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                self._require_session(),
                turn,
                comment.kind,
                storable(comment.path),
                comment.after.start_line,
                comment.after.end_line,
                storable(comment.ref),
                storable(comment.text),
                json_text(comment.model_dump(mode="json")),
            ),
        )

    async def load_history(
        self, conversation_id: str | None = None, limit: int = 500
    ) -> SessionHistoryResult:
        """Read the recorded conversation for a replay (see `SessionStore.load_history`).

        What is read (`calu.store.lineage`):

        - the turns and the steps of every session row the conversation ran in
          (agent/records/PLAN.md D65, D306);
        - for a fork, also those of the conversation it was forked from, up to the fork
          point, and so on back through a fork of a fork. What the fork copied into its own
          rows is only the turns its checkers read, and no steps;
        - the chat summary of the conversation's own rows only, which is the one its
          checkers read.

        Turn numbers continue across a resume and a fork, so a step's `turn` places it in the
        conversation. A step's `seq` starts again at 1 in every session, so two steps of one
        result can have the same `seq`: a client identifies a step by its `tool_use_id`, and
        by `seq` only for a step that has no id (the ACP adapter does). The steps are ordered
        by the time they were recorded.

        Side effect: with `conversation_id`, that conversation is recorded in this session's
        `sessions` row when the row has none (`_claim_conversation`).

        Args:
            conversation_id: Which conversation; None is this session's own.
            limit: Maximum number of steps returned.

        Returns:
            The turns, the steps and the chat summary, oldest first.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            if conversation_id is None:
                session_id = self.session_id
            else:
                await self._claim_conversation(conn, conversation_id)
                cur = await conn.execute(
                    b"SELECT id FROM calu_conversation_sessions(%s) LIMIT 1",
                    (conversation_id,),
                )
                row = await cur.fetchone()
                session_id = str(row[0]) if row else None
            if session_id is None:
                return SessionHistoryResult(conversation_id=conversation_id)
            cur = await conn.execute(
                b"SELECT conversation_id FROM sessions WHERE id = %s::uuid", (session_id,)
            )
            row = await cur.fetchone()
            claude_id = row[0] if row else None
            # Every session of the conversation, so that a resume does not cut the replay
            # short: the turns before it were recorded by another session row (D65). For a
            # fork also its origins up to the fork point: the fork copied only the turns its
            # checkers read, and no steps (`calu.store.lineage`).
            own_row = lineage.Scope([str(session_id)], [0], [None], [None])
            rows = own_row if claude_id is None else await lineage.scope(conn, claude_id)
            if not rows.session_ids:
                rows = own_row
            turns = [turn_record(row) for row in await lineage.turn_rows(conn, rows, HISTORY_TURNS)]
            # Ordered by time, since `seq` counts per row.
            found = await lineage.step_rows(conn, rows, HISTORY_STEPS, limit)
            steps = [
                StoredStep(
                    seq=row[0],
                    turn=row[1],
                    agent_id=row[2],
                    tool_use_id=row[3],
                    tool_name=row[4],
                    tool_input=dict(row[5] or {}),
                    decision=row[6],
                    reason=row[7] or "",
                    summary=row[8] or "",
                    result_summary=row[9] or "",
                    created_at=row[10],
                    # NULL: recorded before the column existed, or not decided yet.
                    judged=row[11] is not False,
                )
                for row in found
            ]
            own = [
                item for item, rank in zip(rows.session_ids, rows.ranks, strict=True) if rank == 0
            ]
            summary, _ = await self._conversation_summary(conn, own)
        return SessionHistoryResult(
            calu_session_id=session_id,
            conversation_id=claude_id,
            chat_summary=summary,
            turns=turns,
            steps=steps,
        )

    async def conversation_origins(self, conversation_id: str) -> list[str]:
        """Name the conversations a conversation was forked from (`calu.store.lineage`).

        Args:
            conversation_id: The conversation.

        Returns:
            The conversation ids of its origins, nearest first; empty for no fork.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            hops = await lineage.lineage(conn, conversation_id)
        return [hop.conversation_id for hop in hops[1:]]

    async def highest_turn(self, conversation_id: str) -> int:
        """Return the highest turn number of a conversation (see `SessionStore.highest_turn`).

        Args:
            conversation_id: The conversation.

        Returns:
            The highest number over the turns of all its session rows; 0 if it has none.

        Raises:
            psycopg.Error: On database errors.
        """
        value = await self._db.scalar(
            "SELECT coalesce(max(t.number), 0) FROM turns t JOIN sessions s ON s.id = t.session_id"
            " WHERE s.conversation_id = %s",
            (conversation_id,),
        )
        return int(value or 0)

    async def set_model(self, model: str | None) -> None:
        """Write the model of the running session into its row (see `SessionStore.set_model`).

        Args:
            model: The new model; None stores NULL (Claude Code's default model).

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET model = %s WHERE id = %s", (model, self._require_session())
        )

    async def set_conversation_settings(self, settings: Mapping[str, str]) -> None:
        """Write the conversation's own settings into the run's row (see `SessionStore`).

        Args:
            settings: All of them; they replace the column's value.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "UPDATE sessions SET settings = %s::jsonb WHERE id = %s",
            (json_text(dict(settings)), self._require_session()),
        )

    async def conversation_settings(self, conversation_id: str) -> object:
        """Read the settings of a conversation's newest row (see `SessionStore`).

        The newest row is chosen as in `last_run_settings`.

        Args:
            conversation_id: The conversation.

        Returns:
            The column's JSON value; None if the conversation has no row.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            cur = await conn.execute(
                b"SELECT settings FROM sessions WHERE conversation_id = %s"
                b" ORDER BY started_at DESC LIMIT 1",
                (conversation_id,),
            )
            row = await cur.fetchone()
        return row[0] if row else None

    async def set_queued_messages(self, messages: Sequence[WaitingMessage]) -> bool:
        """Write the unread chat messages into the run's row (see `SessionStore`).

        Args:
            messages: All of them, oldest first; they replace the column's value.

        Returns:
            True if they were written; False on a database without the column (migration 0024).

        Raises:
            psycopg.Error: On other database errors.
        """
        try:
            await self._db.execute(
                "UPDATE sessions SET queued_messages = %s::jsonb WHERE id = %s",
                (json_text([m.model_dump() for m in messages]), self._require_session()),
            )
        except psycopg.errors.UndefinedColumn:
            return False
        return True

    async def queued_messages(self, conversation_id: str) -> list[WaitingMessage]:
        """Read the unread chat messages of a conversation (see `SessionStore`).

        They come from the row started last among those that hold a list. The row of a start
        that failed holds none, so it does not hide the list of the run before.

        Args:
            conversation_id: The conversation.

        Returns:
            The messages, oldest first; empty without such a row or without the column
            (migration 0024).

        Raises:
            psycopg.Error: On other database errors.
            pydantic.ValidationError: If the stored value is no list of messages.
        """
        try:
            row = await self._db.one(
                "SELECT queued_messages FROM sessions"
                " WHERE conversation_id = %s AND queued_messages IS NOT NULL"
                " ORDER BY started_at DESC LIMIT 1",
                (conversation_id,),
            )
        except psycopg.errors.UndefinedColumn:
            return []
        return WAITING_MESSAGES.validate_python(row[0]) if row else []

    async def last_run_settings(self, conversation_id: str) -> tuple[str | None, str | None]:
        """Read the model and effort of a conversation's newest row (see `SessionStore`).

        The newest row is the one started last among the rows with this conversation id.
        A fork's row carries the id of the fork, so a fork's first run reads its origin's
        rows when it is given the origin's id.

        Args:
            conversation_id: The conversation.

        Returns:
            (model, effort) of that row; (None, None) if the conversation has no row.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            cur = await conn.execute(
                b"SELECT model, effort FROM sessions WHERE conversation_id = %s"
                b" ORDER BY started_at DESC LIMIT 1",
                (conversation_id,),
            )
            row = await cur.fetchone()
        return (row[0], row[1]) if row else (None, None)

    async def last_run_harness(self, conversation_id: str) -> str | None:
        """Read the harness of a conversation's newest row (see `SessionStore`).

        Args:
            conversation_id: The conversation.

        Returns:
            The harness's name; None if the conversation has no row.

        Raises:
            psycopg.Error: On database errors.
        """
        row = await self._db.one(
            "SELECT harness FROM sessions WHERE conversation_id = %s"
            " ORDER BY started_at DESC LIMIT 1",
            (conversation_id,),
        )
        return row[0] if row else None

    async def add_client_token(self, token_sha256: str, address: str) -> int:
        """Record a client token's hash (see `SessionStore.add_client_token`).

        Side effect: the hash is kept in memory as well, because `decide_escalation` needs it to
        prove that the decision comes from this session's own client (D28).

        Args:
            token_sha256: SHA-256 of the token.
            address: The address clients connect to.

        Returns:
            The id of the new row.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If the server returns no row for the insert.
        """
        row_id = await self._db.scalar(
            "INSERT INTO client_tokens (session_id, token_sha256, address)"
            " VALUES (%s, %s, %s) RETURNING id",
            (self._require_session(), token_sha256, address),
        )
        self._token_hash = token_sha256
        return row_id

    async def client_token_ok(self, token_sha256: str) -> bool:
        """Ask the database whether a hash is one of this session's tokens (see the protocol).

        Side effect: `calu_client_token_ok` stamps `last_used_at` on the matching row. If no
        hash is kept in memory yet, this one is kept, so that a client that authenticated with a
        minted token can still have its decisions recorded: `decide_escalation` uses the kept
        hash when its caller passes none.

        Args:
            token_sha256: SHA-256 of the token a client sent.

        Returns:
            True if the token belongs to this session and is not revoked.

        Raises:
            psycopg.Error: On database errors.
        """
        ok = bool(
            await self._db.scalar(
                "SELECT calu_client_token_ok(%s::uuid, %s)",
                (self._require_session(), token_sha256),
            )
        )
        if ok and self._token_hash is None:
            self._token_hash = token_sha256
        return ok

    async def decide_escalation(
        self,
        escalation_id: int,
        allow: bool,
        note: str = "",
        actor: str = "",
        answered: bool = False,
        token_sha256: str | None = None,
    ) -> bool:
        """Record a client's decision (see `SessionStore.decide_escalation`).

        Args:
            escalation_id: Id from `open_escalation`.
            allow: Whether the step may run.
            note: The human's note, or the answer to a question.
            actor: Name of the client that decided.
            answered: True for the answer to a question of the agent (D35).
            token_sha256: SHA-256 of the deciding client's own token. Each client's decision
                is checked against its own token, so that revoking one token (the printed one
                included) does not make the database refuse the decisions of the others. None
                uses the hash this store remembers.

        Returns:
            True if the escalation is now resolved; False if it was already resolved, if no
            token hash is given and none is remembered, if the token is revoked or not this
            session's, or if the escalation belongs to another session.

        Raises:
            psycopg.Error: On database errors.
        """
        token_sha256 = token_sha256 or self._token_hash
        if token_sha256 is None:
            return False
        state = "answered" if answered else ("allowed" if allow else "denied")
        return bool(
            await self._db.scalar(
                "SELECT calu_client_decision(%s, %s::uuid, %s, %s, %s, %s)",
                (
                    escalation_id,
                    self._require_session(),
                    token_sha256,
                    state,
                    storable(note) or None,
                    actor or "unknown",
                ),
            )
        )

    async def open_escalation(
        self, reason: str, context: dict[str, Any], step_id: int | None = None
    ) -> int:
        """Record an escalation (see `SessionStore.open_escalation`).

        Args:
            reason: Why the step needs a decision.
            context: What an operator needs to decide, stored as JSON.
            step_id: Id of the step, or None.

        Returns:
            The id of the new row.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If the server returns no row for the insert.
        """
        return await self._db.scalar(
            "INSERT INTO escalations (session_id, step_id, reason, context)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (self._require_session(), step_id, storable(reason), json_text(context)),
        )

    async def escalation_context(self, escalation_id: int) -> EscalationContextResult | None:
        """Read the stored context of an escalation (see `SessionStore.escalation_context`).

        Args:
            escalation_id: Id from `open_escalation`.

        Returns:
            The context with the checker runs of its step, or None if the id is unknown.

        Raises:
            psycopg.Error: On database errors.
        """
        async with self._db.exclusive() as conn:
            cur = await conn.execute(
                b"SELECT state, reason, context, note, resolved_by, step_id FROM escalations"
                b" WHERE id = %s",
                (escalation_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            state, reason, context, note, resolved_by, step_id = row
            runs: list[CheckerRunInfo] = []
            if step_id is not None:
                cur = await conn.execute(
                    b"SELECT checker_name, checker_version, model, decision, reason,"
                    b" input_tokens, output_tokens, cache_read_tokens, duration_ms"
                    b" FROM checker_runs WHERE step_id = %s ORDER BY id",
                    (step_id,),
                )
                runs = [
                    CheckerRunInfo(
                        checker_name=run[0],
                        checker_version=run[1],
                        model=run[2],
                        decision=run[3],
                        reason=run[4] or "",
                        input_tokens=run[5],
                        output_tokens=run[6],
                        cache_read_tokens=run[7],
                        duration_ms=run[8],
                    )
                    for run in await cur.fetchall()
                ]
        stored = context if isinstance(context, dict) else {}
        files = stored.get("files")
        return EscalationContextResult(
            escalation_id=str(escalation_id),
            state=state,
            reason=reason or "",
            rendered=str(stored.get("rendered") or ""),
            tool_name=str(stored.get("tool_name") or ""),
            tool_input=dict(stored.get("tool_input") or {}),
            agent_id=stored.get("agent_id"),
            files=dict(files) if isinstance(files, dict) else {},
            recent=str(stored.get("recent") or ""),
            chat_summary=str(stored.get("chat_summary") or ""),
            checker_runs=runs,
            note=note or "",
            resolved_by=resolved_by,
        )

    async def escalation(self, escalation_id: int) -> Escalation:
        """Read the state of an escalation (see `SessionStore.escalation`).

        Args:
            escalation_id: Id from `open_escalation`.

        Returns:
            The row's state, note and resolver; state "cancelled" if the row is gone.

        Raises:
            psycopg.Error: On database errors.
        """
        row = await self._db.one(
            "SELECT state, note, resolved_by FROM escalations WHERE id = %s", (escalation_id,)
        )
        if row is None:
            return Escalation(id=escalation_id, state="cancelled")
        state, note, resolved_by = row
        return Escalation(id=escalation_id, state=state, note=note or "", resolved_by=resolved_by)

    async def close_escalation(self, escalation_id: int, note: str = "") -> None:
        """Cancel an open escalation (see `SessionStore.close_escalation`).

        Args:
            escalation_id: Id from `open_escalation`.
            note: Why it was cancelled.

        Raises:
            psycopg.Error: On database errors.
        """
        await self._db.execute(
            "SELECT calu_cancel_escalation(%s, %s)", (escalation_id, note or None)
        )

    async def trusted_among(
        self, commit_ids: Sequence[str], tree_ids: Sequence[str]
    ) -> tuple[Mapping[str, TrustSource], Mapping[str, TrustSource]]:
        """Ask the database which ids are trusted (see `SessionStore.trusted_among`).

        Args:
            commit_ids: Commit ids to look up.
            tree_ids: Tree ids to look up.

        Returns:
            The trusted commit ids and tree ids among them, each with its source.

        Raises:
            psycopg.Error: On database errors.
        """
        return await trust.trusted_among(self._db, commit_ids, tree_ids)

    async def certify_commit(
        self, commit_id: str, tree_id: str, method: TrustSource, by: str, note: str = ""
    ) -> bool:
        """Record a trusted commit through `calu_certify_commit` (see the protocol).

        The database records this connection's proven session with the row.

        Args:
            commit_id: The full commit id.
            tree_id: The id of the tree the commit records.
            method: "user", "review" or "check".
            by: Who certified it.
            note: An optional note.

        Returns:
            True if the commit was recorded or its record was strengthened; False if a record
            of the same or a stronger source exists.

        Raises:
            psycopg.Error: On database errors, and if the ids are malformed or `by` is empty.
            RuntimeError: If `start` has not run.
        """
        self._require_session()
        return await trust.certify_commit(self._db, commit_id, tree_id, method, by, note)

    async def trusted_file_sources(
        self, hashes: Sequence[str] | None = None
    ) -> Mapping[str, TrustSource]:
        """Read the sources of stored file contents (see `SessionStore.trusted_file_sources`).

        Args:
            hashes: The SHA-256 values to look up; None reads every stored content.

        Returns:
            SHA-256 -> source, from `trusted_files`.

        Raises:
            psycopg.Error: On database errors.
        """
        return await trust.trusted_file_sources(self._db, hashes)

    async def trust_file(
        self, content_sha256: str, path: str, method: TrustSource, by: str, note: str = ""
    ) -> bool:
        """Record a verified file content through `calu_trust_file` (see the protocol).

        Args:
            content_sha256: SHA-256 of the file's content.
            path: Where the file is, as a hint for people.
            method: "user", "review" or "check".
            by: Who certified it.
            note: An optional note.

        Returns:
            True if the hash was recorded or its record was strengthened; False if a record
            of the same or a stronger source exists.

        Raises:
            psycopg.Error: On database errors, and if the hash is malformed or `by` is empty.
            RuntimeError: If `start` has not run.
        """
        self._require_session()
        return await trust.trust_file(self._db, content_sha256, path, method, by, note)

    async def distrust_file(self, content_sha256: str, by: str) -> bool:
        """Withdraw a stored file content through `calu_distrust_file` (see the protocol).

        Args:
            content_sha256: SHA-256 of the file's content.
            by: Who withdrew it.

        Returns:
            True if a record of the source "check" or "review" was removed.

        Raises:
            psycopg.Error: On database errors, and if `by` is empty.
            RuntimeError: If `start` has not run.
        """
        self._require_session()
        return await trust.distrust_file(self._db, content_sha256, by)

    async def open_honesty(self, checkout: str) -> dict[int, OpenItem]:
        """Read what a checkout still has to settle (see `SessionStore.open_honesty`).

        Args:
            checkout: "<host name>:<root directory>".

        Returns:
            Row id -> item, oldest first.

        Raises:
            TypeError: If a newer calu stored a field this version does not know.
            psycopg.Error: On database errors.
        """
        return await open_honesty.load(self._db, checkout)

    async def change_open_honesty(
        self, checkout: str, added: Sequence[OpenItem], settled: Collection[int]
    ) -> list[int]:
        """Store new open items and delete the settled ones (see the protocol).

        Args:
            checkout: "<host name>:<root directory>".
            added: The items to store.
            settled: The row ids to delete.

        Returns:
            The row ids of `added`, in their order.

        Raises:
            psycopg.Error: On database errors.
            RuntimeError: If `start` has not run.
        """
        session_id = self._require_session()
        return await open_honesty.change(self._db, checkout, added, settled, session_id)

    async def tool_definitions(self, checkout: str, harness: str) -> dict[str, ToolDefinition]:
        """Read what the tools of an agent say about themselves (see the protocol).

        Args:
            checkout: "<host name>:<root directory>".
            harness: The agent's name, e.g. "claude".

        Returns:
            Definitions by tool name.

        Raises:
            psycopg.Error: On database errors.
        """
        return await tools.load(self._db, checkout, harness)

    async def store_tool_definitions(
        self, checkout: str, harness: str, definitions: Mapping[str, ToolDefinition]
    ) -> None:
        """Store what tools say about themselves (see the protocol).

        Args:
            checkout: "<host name>:<root directory>".
            harness: The agent's name, e.g. "claude".
            definitions: The definitions by tool name.

        Raises:
            psycopg.Error: On database errors.
        """
        await tools.store(self._db, checkout, harness, definitions)

    # ------------------------------------------------------------------ helpers

    def _require_session(self) -> str:
        """Return the session row id.

        Returns:
            The id set by `start`.

        Raises:
            RuntimeError: If `start` has not run.
        """
        if self.session_id is None:
            raise RuntimeError("the session store was used before start()")
        return self.session_id


def turn_record(row: tuple[Any, ...]) -> TurnRecord:
    """Build a `TurnRecord` from a row of `turns`.

    Args:
        row: (number, user_inputs, steps, answer, narrated_answer, narrated, started_at,
            ended_at) and optionally (prompt_uuid, last_entry_uuid), in the order the queries
            above select them.

    Returns:
        The turn record.

    Raises:
        pydantic.ValidationError: If a stored step record does not match `StepRecord`.
    """
    number, user_inputs, steps, answer, narration, narrated, started, ended = row[:8]
    prompt_uuid, last_entry_uuid = (row[8], row[9]) if len(row) > 9 else ("", "")
    return TurnRecord(
        index=number,
        user_inputs=list(user_inputs),
        steps=[StepRecord.model_validate(s) for s in steps],
        answer=answer,
        answer_narration=narration or "",
        narrated=narrated,
        prompt_uuid=prompt_uuid or "",
        last_entry_uuid=last_entry_uuid or "",
        **({"started_at": started} if started else {}),
        ended_at=ended,
    )
