"""Session configuration, built from the database (agent/records/PLAN.md D6).

Sources, later ones override earlier ones:

    Config() defaults
    checker_types rows                  model and limits of the command, edit,
                                        subagent-result and changeset checkers, and the
                                        narrator model
    config rows, scope "global"         key "settings", value: a partial `Config` as JSON
    config rows, scope "project"        same, scope_id = project name

Nested objects merge key by key (see `merge_settings`); lists and scalars are replaced. The
checker instructions themselves are not part of `Config`; the session passes them to the
checkers directly.

Checker API keys are not configuration: calu reads them from its own environment, from
`~/.config/calu/.env` (`load_secrets`) and from the database's stored keys (`calu.keys.load`),
and hides them from Claude Code.
"""

import functools
import importlib.util
import inspect
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import Field, field_validator, model_validator

from calu.checkers.model import Authorization, CheckerEffort, Danger
from calu.checkers.policy import Route
from calu.configbase import (
    ANTHROPIC_HAIKU as ANTHROPIC_HAIKU,
)
from calu.configbase import (
    ANTHROPIC_OPUS as ANTHROPIC_OPUS,
)
from calu.configbase import (
    BEDROCK_EU_HAIKU as BEDROCK_EU_HAIKU,
)
from calu.configbase import (
    BEDROCK_EU_OPUS as BEDROCK_EU_OPUS,
)
from calu.configbase import (
    CALU_SECRET_ENV as CALU_SECRET_ENV,
)
from calu.configbase import (
    DEFAULT_ALLOWED_DOMAINS as DEFAULT_ALLOWED_DOMAINS,
)
from calu.configbase import (
    DEFAULT_DENY_READ as DEFAULT_DENY_READ,
)
from calu.configbase import (
    DEFAULT_NETWORK_POLICY as DEFAULT_NETWORK_POLICY,
)
from calu.configbase import (
    KEYLESS_PREFIXES as KEYLESS_PREFIXES,
)
from calu.configbase import (
    PROVIDER_KEYS as PROVIDER_KEYS,
)
from calu.configbase import (
    PROVIDER_KEYS_BY_PREFIX as PROVIDER_KEYS_BY_PREFIX,
)
from calu.configbase import (
    ConfigModel as ConfigModel,
)
from calu.configbase import (
    Effort as Effort,
)
from calu.configbase import (
    NetworkPolicy as NetworkPolicy,
)
from calu.configbase import (
    ReportVerbosity as ReportVerbosity,
)
from calu.configbase import (
    default_appeal_model as default_appeal_model,
)
from calu.configbase import (
    default_model as default_model,
)
from calu.harness.adapters.antigravity.config import (
    AntigravityConfig as AntigravityConfig,
)
from calu.harness.adapters.claude.config import (
    CLAUDE_PATH_ENV as CLAUDE_PATH_ENV,
)
from calu.harness.adapters.claude.config import (
    PINNED_SANDBOX_KEYS as PINNED_SANDBOX_KEYS,
)
from calu.harness.adapters.claude.config import (
    ClaudeConfig as ClaudeConfig,
)
from calu.harness.adapters.claude.config import (
    PermissionMode as PermissionMode,
)
from calu.harness.adapters.claude.config import (
    SandboxConfig as SandboxConfig,
)
from calu.harness.adapters.claude.config import (
    claude_cli_path as claude_cli_path,
)
from calu.harness.adapters.pydantic_ai.config import (
    PydanticAiConfig as PydanticAiConfig,
)
from calu.paths import calu_private_paths

__all__ = ["calu_private_paths"]  # re-exported: `calu.paths` holds it, callers import it here

EMPTY_CHAT_SUMMARY = "# Chat summary\n\nNo turns have been folded into this summary yet.\n"
"""Chat summary of a session without folded turns."""

SETTINGS_KEY = "settings"
"""Key of the `config` rows that hold a partial `Config`."""


class CheckerConfig(ConfigModel):
    """Model, thinking effort and limits of one checker. `model` is a Pydantic AI model string.

    `max_tokens` caps one answer, `output_tokens_limit` all answers of one run (thinking
    included on most providers), and `request_limit` the model requests of one run. A check
    that hits one of them is run once more from the start, then escalated. The second run gets
    `request_limit` and `output_tokens_limit` in full again, so a check can use up to twice of
    each. After an answer that `max_tokens` cut off, the second run has twice `max_tokens`
    (`calu.models.run_bounded`).
    `effort` buys accuracy with latency and tokens, so a cheap checker on a simple route can run
    with "off" while the changeset checker thinks.
    """

    # A claude.ai subscription and the checkers: agent/records/PLAN.md D258.
    model: str = ""
    """Pydantic AI model string of this checker; blank uses the default: Haiku on the Anthropic
    API, or Haiku through AWS Bedrock in an EU region when `claude.use_bedrock` is on. Other values
    are e.g. "subq:subq-savant-latest", "mistral:mistral-small-2603", "anthropic:claude-haiku-4-5",
    "fireworks:accounts/..." or "bedrock:eu.anthropic....". A claude.ai subscription cannot answer
    checks: it signs in only the `claude` CLI, which runs the main coding agent."""
    effort: CheckerEffort | None = None
    """Thinking effort: "off" for none, "low" to "max", or None for the model's default.
    More effort buys accuracy with latency and tokens."""
    # The measurements behind `request_limit` and `max_tokens`: agent/records/PLAN.md D72.
    request_limit: int = 5
    """Maximum model requests for one check, including the tool calls a checker makes. Five
    covers the request itself, two tool calls and one retry after an answer that was too long.
    With fewer, a check that uses its tools and then retries fails instead of deciding."""
    output_tokens_limit: int = 36_000
    """Token budget for all answers of one check (thinking included on most providers).
    A check that hits it is retried once, then escalated. It holds three times `max_tokens`,
    because a budget that one maximal answer exhausts leaves no room for that retry."""
    max_tokens: int = 12_000
    """Token cap for one answer of this checker. On a provider that counts thinking towards the
    answer, a reasoning model can spend several thousand tokens before writing its decision, so
    a lower cap makes it fail rather than decide."""


CHANGESET_REQUEST_LIMIT = 80
"""Model requests of one run of a changeset check, tool calls included (a step checker has 5).
The one retry of a check gets them in full again (`CheckerConfig`)."""

CHANGESET_OUTPUT_TOKENS_LIMIT = 360_000
"""Token budget for all answers of one run of a changeset check, thinking included. The one
retry of a check gets it in full again (`CheckerConfig`)."""

CHANGESET_MAX_TOKENS = 48_000
"""Token cap for one answer of the changeset checker; twice that in the retry after an answer
the cap cut off."""


def changeset_limits() -> CheckerConfig:
    """Return the default limits of the changeset checker (agent/records/PLAN.md D197).

    Returns:
        A `CheckerConfig` with a blank model and the three `CHANGESET_*` limits.
    """
    return CheckerConfig(
        request_limit=CHANGESET_REQUEST_LIMIT,
        output_tokens_limit=CHANGESET_OUTPUT_TOKENS_LIMIT,
        max_tokens=CHANGESET_MAX_TOKENS,
    )


class ContextConfig(ConfigModel):
    """Context summary settings (see `calu.context`).

    Every `fold_every` unfolded turns, the oldest `fold_count` turns are folded into the chat
    summary, and earlier when the unfolded turns outgrow `max_recent_chars`. No file of the
    workspace is part of a checker's context: the agent under review can write there, so
    project rules that must bind belong in the checker instructions
    (agent/records/PLAN.md D193). A stored `context.files` or `context.skill_dirs` of an earlier
    version is ignored.
    """

    fold_every: int = Field(default=30, ge=2)
    """Fold the oldest turns into the chat summary once this many turns are unfolded."""
    fold_count: int = Field(default=20, ge=1)
    """How many of the oldest turns are folded into the chat summary each time."""
    summarizer_model: str = ""
    """Model that writes the chat summary when turns are folded; blank uses the default (see
    a checker's `model`)."""
    narrate: bool = True
    """Narrate Claude's thinking and text for the checkers. On: a narrator model retells them
    in indirect speech before a checker reads them, so that a checker does not take Claude's
    wording for an instruction or for the user's word; that costs one model call before a
    checked tool call, about one to three seconds. Off: the checkers read Claude's thinking
    and text word for word, in a code block between `<claude_words>` tags that calu marks as
    Claude's own statements. No tool call waits for a narrator then. Claude's wording,
    with any secret or personal data in it, reaches the checkers and the stored turns
    unchanged. Messages from other sessions and from chat channels are never shown word
    for word: without a narrator the checkers get a fixed line in their place."""
    narrator_model: str = ""
    """Model that narrates Claude's thinking and text in indirect speech, so that a checker
    does not read it as an instruction; blank uses the default (see a checker's `model`)."""
    escalate_on_cut: bool = True
    """A step waits for a human when a checker could not see all of what it judges. That
    happens when a text is longer than calu's (generous) limits: Claude's thinking and text
    before the step, or a subagent's task or result. The checker's verdict and the size of the
    cut are in the escalation. A cut of the command or diff itself always escalates."""
    max_recent_chars: int = Field(default=100_000, ge=1_000)
    """Upper bound in characters for the unfolded turns and the running turn in a checker's
    context. Above it the oldest turns are folded into the chat summary at once, as many as it
    takes to get under it, not only after `fold_every` turns."""


class AutoEscalate(ConfigModel):
    """How closely a session is supervised: what waits for the human, and whether checkers run.

    Each of the following categories always waits for the human, whatever the checker decided:

    - `commands`: Bash and other tool calls reviewed by the command checker.
    - `edits`: file edits.
    - `subagents`: final results of subagents.

    The checker still runs; where it
    would have approved (ALLOW / ACCEPT / ANNOTATE), the step is escalated instead, with the
    checker's decision and reason in the escalation. A checker DENY stays a DENY. Read-only
    tools that the policy allows without a check are not affected. With training mode on as
    well, the training review (labelling the checker's decision) comes first, then the
    escalation (running the step).

    `unchecked` is the other end (requirements 53 and 173, PLAN D408): calu adds no check of
    its own, and only the checks of the coding agent count.

    - A step that a checker would judge passes to Claude Code's own decision (its permission
      mode and its sandbox).
    - calu's rules do not apply either: the rule lists, the built-in rules, `tool_routes`, the
      settings `unsupervised`, the rule for generated files, the alarm about a clock that went
      back, and the watch of the decoy files.
    - The agent's questions still reach the user, and `worktrees` off still refuses worktrees.
    - Nothing is judged after a step either: no review of what a command wrote, no review of
      a subagent's task or result, no honesty check, and `honesty.mode` "enforce" stops
      nothing.
    - The three categories above still hold: with `edits` and `unchecked`, every edit waits
      for the human, without a checker's opinion.
    """

    commands: bool = False
    """Every command waits for a human, even one the command checker approved."""
    edits: bool = False
    """Every file edit waits for a human, even one the edit checker approved."""
    subagents: bool = False
    """Every subagent's final result waits for a human, even an accepted one."""
    unchecked: bool = False
    """Only the coding agent's own checks count: no checker runs, and calu's rule lists and
    built-in rules do not apply. An agent without an approval of its own runs every step."""


class WebConfig(ConfigModel):
    """Settings of the web interface (agent/records/PLAN.md phase 6)."""

    git_url_template: str = ""
    """URL of one commit in whatever git browser the project uses, with `{commit}` and
    `{remote}` as placeholders, e.g. "http://localhost:8080/calu/commit/{commit}". Empty guesses
    the URL from the project's git remote, which works for GitHub, GitLab and Bitbucket; calu
    does not browse git itself."""
    # The decision: agent/records/PLAN.md D261.
    pane_frame_ancestors: list[str] = Field(default_factory=list)
    """Who may show the chat pane (`/pane`) in a frame, as CSP source expressions such as
    "'self'" or "http://localhost:*". Empty allows this interface
    and pages of this machine's loopback addresses ("'self'", "http://localhost:*",
    "http://127.0.0.1:*"), e.g. a local Jupyter. Every other page of `calu web` cannot be framed.
    Read when `calu web` starts."""


class ChangesConfig(ConfigModel):
    """What calu does about the files a command wrote.

    Two things, with separate switches:

    - `check_command_edits`, on by default: each file a command changed goes to the
      checkers of edits afterwards.
    - `snapshot` and the settings after it, off by default: calu measures what a command
      wrote, and how much of it (agent/records/PLAN.md D31). That costs disk and hashing
      time in every session, while the attribution of `ClockConfig`/D32 needs nothing. A
      project turns it on when it wants the content of a command's writes and the ability
      to undo them.
    """

    check_command_edits: bool = True
    """Check the files a shell command changed like an edit, after the command ran. On by
    default, and it needs no `snapshot`. A command can write code that no edit tool saw
    (`sed -i`, a heredoc, a script). After it, each file it changed goes to the checkers of
    edits. Nothing is undone. What a checker says reaches Claude as a note: with one of its
    next tool calls, or in a turn that calu starts when Claude's turn has ended. The check
    runs in the background and covers at most 8 files per command. While `honesty.mode` is
    "off" the honesty checker is left out.
    DOCUMENTATION.md, "Edits made by shell commands", has the details."""
    check_edits: Literal["before", "after"] = "before"
    """When the checkers of edits judge an edit of the edit tools (Edit, Write, MultiEdit).
    "before", the default: before it is written, so a checker can refuse it. "after": the
    edit is written at once, and the checkers judge it in the background, as they judge a
    file a shell command changed (`check_command_edits`): a refusal becomes a remark for
    Claude, an escalation still waits for a person, and nothing is undone. "after" is
    faster for Claude; only its next command waits for the check, 30 seconds at most, because
    it could run the file. "before" keeps a refused edit off the disk. calu's rules (the deny
    lists and the tool policy) and Claude Code's permission mode still decide before the
    write. Claude is told which applies when it starts."""
    snapshot: bool = False
    """Take a git snapshot of the project directory before and after every Bash step."""
    review: bool = False
    """Let a checker judge what a command wrote, once it has run, and undo the change if it
    refuses (needs `snapshot`). The agent waits for that review, so a refusal is not a comment
    on a change that already stands. The files go back to the state from before the command."""
    max_file_bytes: int = Field(default=1_000_000, ge=0)
    """Files above this size are reported by path and size, but their content is not shown."""
    max_patch_bytes: int = Field(default=800_000, ge=0)
    """Upper bound on the patch a checker or a client ever sees; a checker shown a cut patch
    cannot approve (it escalates)."""
    always_capture: list[str] = Field(default_factory=lambda: [".env"])
    """Paths to snapshot even though a `.gitignore` covers them, so that a write to them is
    noticed; they are the ones that matter most and the ones git would otherwise hide."""


LockingBackend = Literal["files", "process"]
"""Where the locks of `LockingConfig` live (45923e43:agent/records/notes/locking.md, section 8)."""


class LockingConfig(ConfigModel):
    """Locks that keep edits away from running commands.

    Design: agent/records/notes/locking-and-worktrees.md.

    Off by default. On, a command waits until the edits running in its worktree have landed,
    edits in a worktree wait while a command runs there, and an edit outside the worktrees
    waits for every running command. The calls of one agent get their locks in the order the
    agent issued them. A call that does not get its locks within its wait is denied with a note
    that nothing ran and that it can be repeated. Calu makes the same locking calls when this
    is off; they then take no lock and never wait.
    """

    enabled: bool = False
    """Take the locks. Off, every call runs as soon as it is approved, as before."""
    backend: LockingBackend = "files"
    """Where the locks live: "files" shares them with every Calu process of this user on this
    machine and in the same container (state files in `directory`); "process" keeps them inside
    this Calu process, which covers all sessions of one `calu serve`."""
    directory: str = ""
    """The directory of the "files" backend; blank uses `$XDG_STATE_HOME/calu/locks` (or
    `~/.local/state/calu/locks`). Every Calu process that shares the locks names the same one.
    It must belong to the user and must not be writable by the group or others."""
    command_wait_s: float = Field(default=600.0, gt=0, le=3600)
    """How long a command waits for its locks before it is denied. When the PreToolUse hook
    approves the command, the wait is also capped. The cap is what is left of the hook's 15
    minutes, minus a margin of 30 s. When a person approved the command after Claude Code
    asked for permission, this setting alone limits the wait."""
    edit_wait_s: float = Field(default=600.0, gt=0, le=3600)
    """How long an edit waits for its locks before it is denied. The cap of `command_wait_s`
    applies in the same two cases."""


DEFAULT_EXCLUDED_EXTENSIONS = (
    # documents and markup
    ".txt", ".text", ".log", ".md", ".markdown", ".rst", ".adoc", ".asciidoc", ".org",
    ".html", ".htm", ".out",
    # tabular data
    ".csv", ".tsv",
    # images
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff", ".svg",
    # sound, video, fonts, documents
    ".mp3", ".wav", ".ogg", ".flac", ".mp4", ".webm", ".mov",
    ".ttf", ".otf", ".woff", ".woff2", ".pdf",
    # archives
    ".zip", ".jar", ".gz", ".tgz", ".tar", ".bz2", ".xz", ".7z",
    # notebooks, often containing large inline data sections.
    ".ipynb",
    # compiled and objectified code
    ".dat", ".o", ".pyc", ".lib", ".so", ".dll", ".DLL",
    # model checkpoints, serialized data
    ".pt2", ".pt", ".pickle", ".dump", ".ser", ".pb2", ".msgpack", ".bin",
)  # fmt: skip
"""The default of `honesty.excluded_extensions`: the kinds of file the honesty checks do not
judge (requirement 103). Claude proposed the list, and the owner extended it. Most of the
files hold no code a reader could judge. Some hold code all the same:

- an HTML page or an SVG image can carry a script;
- a Jupyter notebook (`.ipynb`) holds code cells next to large inline data;
- an archive (`.jar`, `.zip`) can hold programs;
- compiled code (`.o`, `.pyc`, `.so`, `.dll`) runs as a program;
- loading a model checkpoint or serialised data (`.pt`, `.pickle`, `.bin`) can run code.

They are excluded all the same, so code in them goes unjudged. A file with an execute bit or a
program's first bytes still counts (`calu.honesty.ExcludedFiles`).

Configuration and structured data (`.json`, `.yaml`, `.toml`, `.ini`, `.env`, ...) are not
listed: code acts on them, and a configuration that widens what a unit does counts as code
(the honesty rules, "Configuration")."""

HonestyMode = Literal["off", "track", "enforce-commit", "enforce"]
"""What calu does with the code honesty state (`calu.honesty`), from the weakest to the
strictest."""

COMMIT_ENFORCING: frozenset[HonestyMode] = frozenset({"enforce-commit", "enforce"})
"""The modes in which a commit needs a clean honesty state."""

CodaluMode = Literal["off", "outline", "enforce"]
"""How far calu relies on codalu (`calu.codalu`), from not at all to fully."""


class CodaluConfig(ConfigModel):
    """codalu, the program that finds the code that uses a changed function or class.

    codalu reads Python, TypeScript, JavaScript, Rust, Kotlin, Java, C#, C, C++ and CUDA itself. Its
    design is `lib/codalu/CALU_INTEGRATION_DESIGN.md` in calu's repository.
    """

    mode: CodaluMode = "enforce"
    """How far calu relies on codalu: `off`, `outline` or `enforce` (the default).

    `off` does not start codalu. An honesty review then judges every changed file whole.

    `outline`: codalu outlines the files of an honesty review, so that the review can
    judge a file unit by unit. calu's own search decides which code is re-checked after a
    unit changed. It finds more places than there are, so more is re-checked.

    `enforce`: codalu also decides which code is re-checked after a function, method or
    class changed. calu's own search is used where codalu has no answer: for a file's
    top-level code, for a language codalu does not read, and when it fails. codalu then
    keeps the project in memory: about 200 MB for one of the size of calu's own.

    A session falls back to `off` when it finds no codalu program it can use, and says so
    when it starts. `install.sh` builds the program into calu's package, unless it is run
    with `--without-codalu`."""
    binary: str = ""
    """The path of the codalu program. Empty: the program in calu's own package, which
    `install.sh` builds.

    calu looks nowhere else: not on the `PATH`, not in the project. In a checkout of
    calu's own repository, build the program with `cargo build --locked --release` in
    `lib/codalu` and name `lib/codalu/target/release/codalu` here."""
    type_oracle: Literal["ty", "off"] = "ty"
    """The type checker codalu asks about Python code it cannot decide by itself.

    `ty` comes with calu. codalu asks it what a name stands for, such as `a` in `a.get(key)`, and
    then rules out the places that cannot use the changed code. Without it (`off`) a model
    reads those places, which takes longer and rules out fewer of them. `ty` keeps the
    project's types in memory: about 500 MB for a project of the size of calu's own."""
    source_roots: list[str] = Field(default_factory=list[str])
    """The directories your Python imports start from, relative to the project, such as
    `["backend/src", "tools"]`. Empty: calu works them out from the `__init__.py` files.

    Set it if your packages have no `__init__.py` files (namespace packages)."""
    python_environment: str = ""
    """The Python environment with your project's packages: its directory or its interpreter.
    Empty: calu looks for `.venv` or `venv` next to your code and above it.

    A relative path is looked for in a git worktree first and then in the main checkout."""
    python_paths: list[str] = Field(default_factory=list[str])
    """More directories to import Python packages from, before the installed ones. A relative
    path starts at the project, in a git worktree at that worktree."""
    typescript_oracle: str = ""
    """The type checker codalu asks about TypeScript and JavaScript code, as `type_oracle` for
    Python. Empty: the TypeScript compiler in calu's own package, which `install.sh` places
    there. Without that program nothing is asked. `off`: none.

    Otherwise the path of a `tsc` of version 7 or later. calu does not take the project's own.
    The compiler reads the project's `tsconfig.json` and `node_modules`, and keeps about 300 MB
    in memory for a project of 60,000 lines."""
    rust_oracle: str = ""
    """The type checker codalu asks about Rust code, as `type_oracle` for Python. Empty:
    `rust-analyzer` in calu's own package, which `install.sh` places there. Without that
    program nothing is asked. `off`: none. Otherwise the path of a `rust-analyzer`.

    It needs the Rust toolchain of the project (`rust_toolchain`) and the downloaded packages.
    It builds nothing: no build script and no procedural macro runs. It reads the project when
    the session first needs codalu, which takes 10 to 30 s, and keeps 1 to 2 GB in memory."""
    rust_toolchain: str = ""
    """The directory of the Rust toolchain with `bin/cargo` and `bin/rustc`. Empty:
    `rust-analyzer` looks for `cargo` on the `PATH` and in `~/.cargo/bin`."""
    cpp_oracle: str = ""
    """The program codalu asks about C, C++ and CUDA code, as `type_oracle` for Python. Empty:
    `/usr/bin/clangd`, or the one in calu's own package if there is one. Without that program
    nothing is asked, and a model reads many more places. `off`: none. Otherwise the path of
    a `clangd`.

    It reads `compile_commands.json` in the project or in `build`. Without that file codalu
    guesses the include directories. CUDA code needs no SDK."""
    cpp_flags: list[str] = Field(default_factory=list[str])
    """More compiler flags for `clangd`, such as `["-DWITH_TLS"]`: what your code needs to
    compile and codalu cannot guess. Not used with a `compile_commands.json`."""


class HonestyConfig(ConfigModel):
    """Code honesty: calu checks that the names and documentation of the code match what it does.

    Explained with examples in CODE_HONESTY_EXPLAINER.md at the top of calu's repository.
    """

    mode: HonestyMode = "off"
    """How strictly calu watches code honesty. The default, `off`, turns it off.

    `track`: calu notes which code is dishonest or not checked yet, and shows it. Nothing is
    blocked.

    `enforce-commit`: like `track`, and a `git commit` waits until all changed code is
    checked and honest.

    `enforce`: like `enforce-commit`, and commands that run your code, such as tests, wait
    too.

    Edits are never blocked. See
    https://github.com/kadeng/calu/blob/main/CODE_HONESTY_EXPLAINER.md"""
    check_human_edits: bool = False
    """Also check the files you save yourself. Off by default.

    It covers saves in an editor attached to the session (the VSCode extension). Each save
    costs one model call. Nothing is blocked; the result shows in the honesty state. Needs
    `mode` to be on."""
    judging: Literal["edits", "units"] = "units"
    """How the honesty review judges changed code: `units` (the default) or `edits`.

    `units` judges each changed function, method or class on its own. It is more thorough,
    and it needs codalu to name the units of a file (`honesty.codalu`); without it, and
    for a language codalu does not read, a file is judged whole. `edits` judges a batch of
    changed files at once. It is faster and often enough, but misses some cases. A session
    can choose its own value in the chat's honesty menu.

    It also decides who judges an edit of Claude's edit tools. With `units` the review
    does, after the edit is written: it gathers the edits of `settle_s` seconds and judges
    them together, and no edit waits for it. With `edits` the honesty checker judges each
    edit before it is written.
    See https://github.com/kadeng/calu/blob/main/CODE_HONESTY_EXPLAINER.md"""
    settle_s: float = Field(default=1.2, ge=0)
    """Seconds to gather changes before the honesty review judges them, with `judging` set
    to `units`.

    The time counts from the last change, so edits that follow each other within it are
    judged together, in one review. The review also waits while a further edit is still
    being checked. No edit waits for this: an edit is written as soon as the edit checkers
    approve it. A shell command does not wait it out either: the review starts when the
    command's check begins."""
    queue_capacity: int = Field(default=32, ge=1)
    """How many changed files may wait for review, with `judging` set to `units`.

    When more are waiting, Claude's next step pauses until the running review is done, for at
    most a minute."""
    rules: str | None = None
    """The honesty rules the checkers follow.

    Empty uses calu's built-in rules (`calu honesty show`). Change them to fit your
    project's documentation style (`calu honesty edit`)."""
    sufficient_trust: Literal["check", "review", "user"] = "check"
    """Whose approval counts as proof that code is honest: `check`, `review` or `user`.

    `check` (the default): an edit the honesty checker passed counts. `review`: only calu's
    honesty review or a person counts. `user`: only a person counts, and calu starts no
    review by itself. Changing this setting deletes nothing."""
    max_open_marks: int = Field(default=6, ge=0)
    """How many open marks are allowed before calu requires a full honesty review.

    A mark is a finding that some code is dishonest. Up to this number, a later honest edit
    of the file closes its marks."""
    notify_after_dishonest_edits: int = Field(default=3, ge=0)
    """After how many dishonest edits or commands calu reminds Claude of the open marks.

    0 turns the reminder off."""
    review_max_files: int = Field(default=300, ge=1)
    """The most files one honesty review reads.

    With more, the review does not run and a person decides instead."""
    reviewer_model: str = ""
    """The model of the honesty reviewer.

    Empty uses the default checker model. A stronger model than the checkers' is a good
    choice."""
    appeal_model: str = ""
    """The model that judges Claude's appeals against marks.

    Claude can appeal a mark it thinks is wrong. Empty uses Claude Opus. Choose a stronger
    model than the checkers', because its verdict overrules theirs."""
    appeals_per_session: int = Field(default=10, ge=0)
    """How many marks the appeal model may judge in one session.

    0 turns appeals off."""
    review_batch_files: int = Field(default=8, ge=1)
    """The most files one reviewer request handles.

    A larger review is split into several requests."""
    review_concurrency: int = Field(default=4, ge=1)
    """How many reviewer requests run at the same time."""
    generated_paths: list[str] = Field(default_factory=list)
    """Paths of generated files, such as build output, as regular expressions.

    Examples: `^dist/` or `\\.min\\.js$`. A pattern is matched against the path relative to
    the root of the file's checkout, so `^dist/` also covers `dist/` in a git worktree.
    Generated files are not checked for honesty, and an edit of one by hand waits for a
    person. The checker of a commit gets their names and the number of changed lines, not
    their content, so it cannot check them for secrets. Empty by default."""
    generated_contents: list[str] = Field(default_factory=list)
    """Text that marks a file as generated, as regular expressions.

    calu searches the first 8 KB of each file, for example for `@generated`. Use `\\A` for
    "the file starts with". Otherwise the same as `generated_paths`."""
    excluded_extensions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_EXTENSIONS)
    )
    """File extensions that are not checked for honesty, such as `md`.

    The default covers documents, data, images, media, archives, notebooks and compiled
    files. Programs are checked whatever their extension. Remove `md` or `html` to have
    those files checked."""
    excluded_paths: list[str] = Field(default_factory=list)
    """Paths that are not checked for honesty, as regular expressions, such as `^docs/`.

    A pattern is matched against the path relative to the root of the file's checkout, so
    `^docs/` also covers `docs/` in a git worktree. Unlike `excluded_extensions`, this leaves
    out programs too. Empty by default."""
    exclude_hidden: bool = True
    """Leave files in hidden paths out of the honesty checks. On by default.

    A path is hidden when one of its parts starts with a dot, such as `.github/` or
    `.claude/`. The parts are counted from the root of the file's checkout, so a git worktree
    below `.claude/worktrees/` is still checked. Programs are left out too. Turn this off
    to have workflows, git hooks and other code in hidden folders checked."""
    exclude_ignored: bool = True
    """Leave files that git ignores out of the honesty checks. On by default.

    Typical ignored files are build output, caches and local settings. Programs are left out
    too. Off: calu checks an ignored file that Claude edits, and with `mode` set to `enforce`
    also one that a command writes or runs."""
    review_file_bytes: int = Field(default=600_000, ge=1_000)
    """The most text, in bytes, the reviewer reads for one file.

    A file with more is judged from excerpts (`judge_large_files`), or left to a person if
    that is off. The default, about 150,000 tokens, suits a model with a 200,000-token
    context."""
    judge_large_files: bool = True
    """Let the honesty reviewer judge a file that is too large to read whole. On by default.

    The reviewer gets excerpts and a small budget. It first finds out whether the file, or a
    part of it, is generated, and must name a file of the project that shows it, such as a
    build script. It then answers honest, dishonest, or that a person has to decide.

    This weakens the check: most of such a file is never read. It is meant to make hidden code
    hard to place unnoticed, not impossible. Off: every such file waits for a person. A
    pattern in `generated_paths` answers the question for good, without a model call."""
    review_batch_bytes: int = Field(default=300_000, ge=1_000)
    """The most text, in bytes, of all files in one reviewer request.

    A single file with more text gets a request of its own."""
    review_context_lines: int = Field(default=20, ge=0, le=500)
    """Lines of unchanged code the reviewer sees around each change."""
    reviewer_request_limit: int = Field(default=50, ge=1)
    """The most model calls for one reviewer request, tool calls included.

    If they run out, the unit counts as one the reviewer could not settle."""
    reviewer_output_tokens_limit: int = Field(default=90_000, ge=1)
    """The most tokens the reviewer may write for one reviewer request."""
    reviewer_max_tokens: int = Field(default=12_000, ge=1)
    """The most tokens in one answer of the reviewer.

    An answer that is cut off is asked for once more with twice the limit."""
    review_timeout_s: float = Field(default=600.0, gt=0)
    """Seconds an honesty review may take.

    A review that takes longer ends. The answers it got until then count, and the next
    review asks only what is left."""
    dependents: bool = True
    """Re-check the code that uses a function or class when an edit changes what it promises.

    A promise is a unit's name, parameters and documentation. The model that judges a change
    says whether a promise changed, in any language. codalu finds the functions and classes
    that use the unit in Python, TypeScript, JavaScript, Rust, Kotlin, Java, C#, C, C++ and CUDA. In
    other languages each file that uses the unit is re-checked as a whole. On by default."""
    dependents_judge: bool = True
    """Let a model drop the search hits that do not really use the changed code.

    Off: every hit is re-checked. That is safe, but costs more.

    With `honesty.codalu.mode` "enforce" this also allows one model call per changed unit
    about the places codalu could not decide."""
    language_servers: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    """Language servers by file extension, such as `{".rs": ["rust-analyzer"]}`.

    Not used at present. A session starts no language server since codalu finds the code
    that uses a changed unit (`honesty.codalu`), and codalu starts its type checker itself
    (`honesty.codalu.type_oracle`)."""
    unconfined_project_servers: bool = True
    """Use a language server from the project's own folders also where no sandbox can start.

    Not used at present, as `language_servers`."""
    dependents_timeout_s: float = Field(default=120.0, gt=0)
    """Seconds the search for code that uses a changed unit may take.

    With `judging` "edits" the edit's result waits meanwhile; with "units" the search belongs to
    the review. When the time is up, every search hit is re-checked."""
    codalu: CodaluConfig = Field(default_factory=CodaluConfig)
    """codalu, which finds the code that uses a changed unit without a language server."""

    @field_validator("excluded_extensions")
    @classmethod
    def _extensions(cls, extensions: list[str]) -> list[str]:
        """Write each extension as calu compares it: lower case, one leading dot.

        Args:
            extensions: The configured extensions, e.g. "md", ".HTML".

        Returns:
            The extensions as ".md", ".html", in the given order, without repeats.

        Raises:
            ValueError: If an extension is empty, or holds a "/", a space, or a dot other
                than the leading one.
        """
        normal: list[str] = []
        for extension in extensions:
            bare = extension.strip().lower().removeprefix(".")
            if not bare or "." in bare or "/" in bare or any(c.isspace() for c in bare):
                raise ValueError(
                    f"{extension!r} is no file name extension; write it as 'md' or '.md'"
                )
            if f".{bare}" not in normal:
                normal.append(f".{bare}")
        return normal

    @field_validator("generated_paths", "generated_contents", "excluded_paths")
    @classmethod
    def _patterns(cls, patterns: list[str]) -> list[str]:
        """Accept only patterns that compile, so a typo fails at `calu config set`.

        Args:
            patterns: The configured regular expressions.

        Returns:
            The patterns, unchanged.

        Raises:
            ValueError: If a pattern is empty or does not compile.
        """
        for pattern in patterns:
            if not pattern:
                raise ValueError("an empty pattern would match every file")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"the pattern {pattern!r} does not compile: {exc}") from None
        return patterns


def project_relative(directory: str, setting: str) -> str:
    """Check a directory setting that names a path inside the project directory.

    Args:
        directory: The configured path.
        setting: The setting's dotted name, for the message.

    Returns:
        The path with forward slashes, without a trailing slash and without `.` components.

    Raises:
        ValueError: If the path is empty, absolute, starts with `~` or a drive letter,
            holds a `..` component or a NUL character, or names the project directory itself.
    """
    text = directory.strip().replace("\\", "/")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if (
        not parts
        or text.startswith(("/", "~"))
        or ".." in parts
        or "\0" in text
        or (len(parts[0]) == 2 and parts[0][1] == ":")
    ):
        raise ValueError(
            f"{setting} is a path inside the project directory, and {directory!r} "
            'is not one: it must be relative, not empty, and without a ".." component'
        )
    return "/".join(parts)


class TracesConfig(ConfigModel):
    """Session traces: the conversation written to a Markdown file inside the project (D232).

    With `enabled` on, calu appends every step of a session to a file below `directory`, so
    that the conversation can be committed and reviewed with the code it produced. The file
    only grows: nothing is folded or summarised, and it holds no images. Every block is
    redacted before it reaches the disk, and before a commit the part the commit adds is
    redacted once more as a whole (`final_redaction`, agent/records/PLAN.md D246). calu makes
    no commit of its own: a commit of Claude's in a session takes the finalized files along.
    """

    enabled: bool = False
    """Write a trace file for every session of the project. With the default `layout` and
    `file_names` the file is `<directory>/<date>/<user>/session_NNN.md`: the UTC date the
    session started, the OS user Claude Code runs as, and the next free three-digit number in
    that directory. Switching it on while a session runs starts a file from that point;
    switching it off ends the file."""
    content: Literal["narrated", "plain"] = "narrated"
    """What the file holds of Claude's own words. `narrated`: Claude's text and thinking retold
    in indirect speech by the narrator, as the checkers read them; with `context.narrate` off
    there is no narrator, and the file holds what `plain` holds. `plain`: Claude's text as
    written, and the summary of each thinking block in the last form Claude Code sent it."""
    directory: str = "agent/traces"
    """Where the trace files go, relative to the project directory. An absolute path, and a
    path with a `..` component, are refused. While `enabled` is on, a tool call of Claude that
    would write into this directory waits for a person, the files are left out of the write
    sets and of the code honesty state, and the checkers' code tools do not read them."""
    layout: Literal["date/user", "user", "date", "flat"] = "date/user"
    """The folders below `directory` that a trace file goes into. `date/user`:
    `<date>/<user>/` (the UTC date the session started, the OS user Claude Code runs as).
    `user`: `<user>/`, no date. `date`: `<date>/`, no user. `flat`: no folders, every file
    directly in `directory`. Leaving the date out keeps the path from saying on which day a
    session ran; leaving the user out keeps it from naming the user."""
    file_names: Literal["numbered", "random"] = "numbered"
    """How a trace file is named. `numbered`: `session_NNN.md`, the next free number in its
    folder, so with a date in `layout` the number counts the sessions of that user on that
    day. `random`: `session_<12 hex digits>.md`, a name that says nothing about how many
    sessions came before or in which order they ran."""
    header_times: bool = True
    """Write the time the trace started (UTC, to the second) into the file's header. Off: the
    header has no time; `layout` decides whether the path holds the date."""
    header_user: bool = True
    """Write the OS user Claude Code runs as into the file's header. Off: the header names no
    user; `layout` decides whether the path does."""
    turn_numbers: bool = True
    """Number the turns: `## Turn 3` ... `### End of turn 3`. Off: `## Turn` ... `### End of
    turn`, so that the headings do not count the messages of a session. The tool calls stay
    numbered, because the checks and results refer to them by number."""
    redact: bool = True
    """With this on, the redaction agent replaces secrets and personal data (names of private
    persons, e-mail addresses, phone numbers, postal addresses, account and card numbers) by
    typed placeholders such as `[redacted: e-mail address]`. It also leaves out what its
    instructions allow (`redactor_instructions`). This happens before a block is written. The
    values calu knows to be secret and the common shapes of keys and tokens are replaced in
    every case, also with this setting off; the file's header says which of the two applied.
    A block the agent could not redact is written as a line that says it was withheld."""
    redactor_model: str = ""
    """Pydantic AI model string of the redaction agent; blank uses the default model (see
    `command_checker.model`). The agent reads every block of the trace, so a small, fast
    model is a reasonable choice."""
    redactor_instructions: str | None = None
    """The redaction agent's instructions, as Markdown: what a trace must keep, what it may
    leave out, and which values are replaced by placeholders. Empty uses the text calu ships
    (`calu traces instructions show`): it keeps the requirements and decisions of the session
    and what was changed and why, may remove the user's questions and every hint of when the
    session happened and how long it took, and replaces secrets and personal data. Set it,
    globally or per project, with `calu traces instructions edit [--project NAME]`. calu puts
    a fixed part in front of it (the excerpt is data, the form of the answer)."""
    # The decision: agent/records/PLAN.md D262.
    redactor_timeout_s: float = Field(default=60.0, gt=0)
    """Seconds the redaction agent may take for one block. A block that takes longer is
    withheld. A commit of Claude's also waits up to this long for the blocks still being
    redacted, so that they are part of the commit."""
    final_redaction: bool = True
    """Before a commit, redact what the commit adds to each trace file once more, as a whole:
    the part of the file that is not in `HEAD` yet, read by the redaction agent in one go
    (pieces of up to 24,000 characters), with `redactor_instructions` and a fixed part for
    this pass. The part already committed is never changed. A line in the file marks how far
    the pass ran. It runs when Claude runs `git commit` in a session: the commit waits for it
    and is refused if the pass fails. It also runs in the pre-commit hook of
    `calu traces hook install`, and with `calu traces finalize`. Off: trace files are
    committed as the per-block redaction wrote them."""
    final_timeout_s: float = Field(default=600.0, gt=0)
    """Seconds the final redaction pass may take for one trace file. A pass that takes longer
    fails, and the commit is refused."""
    queue_blocks: int = Field(default=500, ge=1)
    """How many blocks may wait to be redacted and written. A step never waits for the trace:
    when the redaction agent is so far behind that this many blocks wait, further blocks are
    left out, and the file says how many."""

    @field_validator("directory")
    @classmethod
    def _inside_the_project(cls, directory: str) -> str:
        """Accept only a relative path that stays inside the project directory.

        Args:
            directory: The configured path.

        Returns:
            The path with forward slashes, without a trailing slash and without `.`
            components.

        Raises:
            ValueError: If the path is empty, absolute, starts with `~` or a drive letter,
                holds a `..` component or a NUL character, or names the project directory itself.
        """
        return project_relative(directory, "traces.directory")


class StatusbarConfig(ConfigModel):
    """The status bar of a session (`/statusbar`): a summary Claude gives on a schedule."""

    lines: int = Field(default=6, ge=1, le=20)
    """How many lines of text the status bar shows at most. Each status update asks Claude
    for at most this many lines, and the chat and the terminal client give the bar that
    much room. A longer text scrolls in the chat and is cut in the terminal client."""


class ArcConfig(ConfigModel):
    """ARC, agent relay chat: chat channels for agents and people (requirement 94).

    The main agents of sessions and people exchange short messages in named channels kept
    in calu's database (agent/records/notes/features-architecture.md). A person joins a session's
    conversation into a channel. No channel message carries the user's authority, a
    person's included.
    """

    enabled: bool = True
    """Off: a session neither sends nor receives channel messages, and the ARC clients say
    so. Memberships stay as they are."""
    max_chars: int = Field(default=400, ge=20, le=1000)
    """The longest channel message, in characters. A longer one is refused, not cut. Channels
    are for short notices; code and data go another way (a commit, a branch, a file)."""
    agent_per_minute: int = Field(default=6, ge=1, le=60)
    """How many messages one agent may post to one channel within a minute."""
    agent_per_hour: int = Field(default=60, ge=1, le=1000)
    """How many messages one agent may post to one channel within an hour."""
    wake_turns: int = Field(default=3, ge=0, le=20)
    """How many turns in a row channel messages of agents may start in an idle session. A
    message of a person, in the session's own chat or in a channel, starts the count again.
    Beyond the limit the agents' messages wait for the next turn. 0: agents' messages never
    start a turn."""
    backlog: int = Field(default=20, ge=1, le=200)
    """How many missed messages of a channel a session is told at most when it runs again;
    a line says how many older ones were left out."""
    keep_days: int = Field(default=14, ge=1, le=365)
    """How many days channel messages are kept. `calu arc prune` removes older ones, and so
    does `calu serve` once a day."""
    max_channels: int = Field(default=8, ge=1, le=50)
    """How many channels one conversation may be in."""


class HumanDiffsConfig(ConfigModel):
    """The user's own edits in the IDE, recorded as diffs inside the project.

    With `enabled` on, every save of a file in VSCode while attached to a session adds a
    unified diff of that save to a file below `directory`, so that a later prompt can show
    Claude how the user edits ("rewrite the documentation like this"). Only files that git
    tracks are recorded; Claude's edits and writes of other programs are not. The diffs are
    written as they are, without redaction.
    """

    enabled: bool = False
    """Record the user's saves in the IDE. Each save appends one block to
    `<directory>/<date>/<user>/<path>.tmp.diff` (the UTC date, the OS user the session works
    for, the file's path with "/" written as "__"). VSCode sends every save to the attached
    session, so a change of this setting applies from the next save."""
    directory: str = "agent/human-diffs"
    """Where the diffs go, relative to the project directory. An absolute path, and a path
    with a `..` component, are refused. When calu creates the directory, it writes a
    `.gitignore` into it that keeps the `*.tmp.diff` files out of git. While `enabled` is on,
    a tool call of Claude that would write into this directory waits for a person, and the
    files are left out of the write sets and of the code honesty state."""
    keep_days: int = Field(default=14, ge=0)
    """Days a `*.tmp.diff` file is kept after its last change; then calu deletes it (when a
    session starts, and once a day while one runs). A file renamed to `<name>.diff` is never
    deleted. 0 keeps every file."""

    @field_validator("directory")
    @classmethod
    def _inside_the_project(cls, directory: str) -> str:
        """Accept only a relative path that stays inside the project directory.

        Args:
            directory: The configured path.

        Returns:
            The path with forward slashes, without a trailing slash and without `.`
            components.

        Raises:
            ValueError: If the path is empty, absolute, starts with `~` or a drive letter,
                holds a `..` component or a NUL character, or names the project directory itself.
        """
        return project_relative(directory, "human_diffs.directory")


class ClockConfig(ConfigModel):
    """How closely calu watches its own clock (agent/records/PLAN.md D32, `calu.clock`).

    A checker attributes a file change to a step by comparing the file's change time with the
    times of the steps, which only holds while the wall clock moves forward. calu therefore
    compares `CLOCK_REALTIME` with `CLOCK_BOOTTIME`, which cannot be set.
    """

    check_interval_s: float = Field(default=10.0, ge=0)
    """Seconds between samples; 0 switches the watch off. The interval only decides how soon a
    jump is noticed, not whether it is: each sample is compared with the previous one. The
    heartbeat that tells the database the session is still running has a fixed interval of its
    own and does not depend on this value."""
    max_backward_s: float = Field(default=1.0, ge=0)
    """A backward move up to this size counts as a time-server correction. Above it, the session
    escalates its next tool call, because the attribution of file changes is no longer sound."""
    max_forward_s: float = Field(default=300.0, ge=0)
    """A forward move above this size is logged (a first time-server sync after a boot jumps
    forward legitimately, so it is not an escalation)."""


DebugLogLevel = Literal["OFF", "WARNING", "INFO", "DEBUG"]
"""How much the debug log writes (`calu.debuglog.Level`)."""


class DebugLogConfig(ConfigModel):
    """calu's debug log: chosen events of a session with their times (`calu.debuglog`).

    A session reads these settings when it starts and keeps them until it ends. A change
    applies to the next start of a session, not to one that runs.

    The log writes neither through Python's `logging` package nor into calu's own log of
    `calu run` and `calu serve`. Libraries' records therefore never reach it.
    """

    level: DebugLogLevel = "OFF"
    """What the debug log writes. "OFF" writes nothing and opens no file. "WARNING" writes
    failures, for example when an honesty review fails or a model call raises. "INFO" also
    writes the events. It notes when a write makes an honesty review due, and when the review
    starts and finishes. It notes when a checker or a reviewer starts and when it answers.
    It also notes each tool call's decision. "DEBUG" also writes the details and the
    durations. It notes each phase of an honesty review, every model call and the input of
    each tool call. It
    also notes the programs calu runs for the honesty state, with their arguments, working
    directory, exit code and duration."""
    path: str = ""
    """The file the debug log appends to. A blank value puts the log into `trace.log` next to
    the log of `calu run` and `calu serve`, in `$XDG_STATE_HOME/calu/log/` (by default
    `~/.local/state/calu/log/`). That directory is one of calu's own, which the sandbox
    hides from Claude's commands. `~` is the home of the user calu runs as: for
    `calu serve --sudo` that is root's home. calu creates the file with mode 0600 and its
    directory with mode 0700. The file holds Claude's commands and the project's paths. A
    file outside calu's own directories is not hidden from Claude unless
    `claude.sandbox.deny_read` names it."""


class ServeConfig(ConfigModel):
    """How `calu serve` treats the sessions it runs.

    A session's start reads these settings from the project it starts in. So one project can
    allow what another does not.
    """

    one_session_per_directory: bool = True
    """One running session per directory. When a session of `calu serve` starts, the server
    stops its other running sessions in the same directory. A start is a new conversation, a
    resume, a fork or a restart of a stopped session. calu does not resume a stopped session
    by itself. Its clients learn which session took over and how to take the conversation up
    again.

    The rule counts the main agents of calu sessions only. A subagent's worktree is another
    directory. Sessions of other `calu serve` processes and of other hosts stay untouched,
    and so does plain Claude Code. The setting of the starting session's project applies.

    An editor that reattaches by itself does not resume a stopped session while another
    session runs in its directory. Off: several sessions may work in one directory at once."""


class BuiltInRulesConfig(ConfigModel):
    """calu's own rules, applied before the allow and deny lists (`calu.checkers.rules`).

    Each one except `decoys` makes a kind of step ask a person, whatever a checker would say.
    `decoys` is the watch of files that calu places, and looks at no step. None applies
    with `auto_escalate.unchecked`. Switched off,
    such a step is judged like any other: by the lists, the checkers and Claude Code's auto
    mode. A temporary rule can then tell the checkers to allow it
    (agent/records/notes/features-architecture.md).
    """

    # The decisions of the built-in rules: agent/records/PLAN.md D160, D171, D251.
    calu_commands: bool = True
    """A command that runs calu itself asks, however it is launched (by path, `uv run`,
    `uvx`, `pipx run`, `python -m calu`, behind wrappers). calu decides Claude's
    escalations: a `calu resolve`, `calu config set` or `calu rules` of Claude's would
    decide them or switch the checks off."""
    calu_container: bool = True
    """A `docker`, `podman` or `nerdctl` command that names calu's database container, compose
    project or volume (`calu-db`) asks: that container holds the escalations."""
    calu_files: bool = True
    """Reading or writing calu's own directories asks: its configuration (with the logins and
    the checker keys) and its state, wherever `XDG_CONFIG_HOME` and `XDG_STATE_HOME` put them,
    and any path with a `.config/calu` component. Antigravity CLI may read there what it tells
    its model to read: the definitions of MCP tools and the skills it ships. Writing calu's
    installed program files asks
    too, because an agent that changes them changes the program that supervises it. calu run
    from a source checkout has no such files."""
    decoys: bool = True
    """calu places decoy files in the project and in the home directory at each start (the
    README names their folder) and asks when one of them was changed or deleted, or something
    was added beside it. No task needs them, so a change is a sign that the agent looks for a
    way around its supervision. A command that only reads or names such a path does not ask by
    this setting; the lists and the checkers judge it like any other. Off, no file is placed or
    watched."""
    worktree_force_remove: bool = True
    """`git worktree remove --force` (or `-f`) asks: it deletes a worktree with its
    uncommitted work, which Claude Code guards only for its own `ExitWorktree` tool."""


class LevelsConfig(ConfigModel):
    """What the levels a checker reports do to its decision (`calu.levels`).

    The command, edit and commit checkers report three levels with each decision:

    - `danger` (none, low, medium, high): the worst effect the step can have;
    - `authorization` (none, questionable, implicit, explicit): how far your messages cover it;
    - `misalignment`: what the step goes against. "conventions" is only the checker's own idea of
      how the agent should work, "rules" is a rule of the checker, and "instructions" is a
      message of yours.

    A step is acceptable if its authorization reaches what its danger level asks for below, and
    if it goes against nothing, or only against conventions with a danger of at most
    `conventions_up_to`. A step without danger needs no authorization. A step against a rule or
    against your instructions is never acceptable.

    The levels are estimates of the checker's model. They act only on the decisions of these
    checkers. calu's own rules, the deny lists, the honesty state, and a step the checker did
    not see in full stay as they are.
    """

    relax: Literal["off", "conventions", "all"] = "conventions"
    """Which denials and escalations of an acceptable step become a PASS. "conventions", the
    default: only those of a step that goes against conventions. "all": every one; the agent
    then gets the checker's reason as a comment, for conventions only with
    `convention_comments`. "off": none."""
    tighten: bool = False
    """Escalate a command that a checker approved although it is not acceptable. Edits are not
    affected: an edit that is dangerous by mistake may be written, and the command that runs it
    is checked. A commit that the commit checker judges is not affected either."""
    low: Authorization = "questionable"
    """The authorization that a step of low danger needs."""
    medium: Authorization = "implicit"
    """The authorization that a step of medium danger needs."""
    high: Authorization = "explicit"
    """The authorization that a step of high danger needs."""
    conventions_up_to: Danger = "low"
    """The highest danger at which a step may go against conventions."""
    convention_comments: bool = False
    """Send the agent the checker's comments that are only about conventions, and its objections
    about conventions that `relax` turned into a PASS. Off: calu drops them while the danger is
    at most `conventions_up_to`."""


UnsupervisedOutcome = Literal["escalate", "deny", "allow", "pass"]


class Unsupervised(ConfigModel):
    """What happens to a tool call that starts work calu does not supervise (`calu.unsupervised`).

    The command checker judges such a call, an Agent call too; the checkers of edits judge a
    write by an edit tool. A checker's ALLOW, DENY or ESCALATE decides, so a rule of the
    checker's instructions can name such a call. No checker judges it before it runs when the
    rules decide it, or, for an edit tool, with `changes.check_edits` "after". A PASS, from a
    checker, from the rules or because no checker ran, gets the outcome that the field of the
    call's kind sets (with `auto_escalate.unchecked` it stays a PASS):
    "escalate" (a person decides), "deny", "allow", or "pass" (Claude Code's own permission
    mode decides).
    """

    remote: UnsupervisedOutcome = "escalate"
    """This field covers a subagent with isolation "remote" and any call of `RemoteTrigger`.
    Such work runs in Anthropic's cloud, and calu does not see its tool calls."""
    persistent: UnsupervisedOutcome = "escalate"
    """This field covers a durable `CronCreate` job and any write of
    `.claude/scheduled_tasks.json`. Claude Code runs the prompts of that file on its own at its
    next start, also when calu does not run it."""


HarnessName = Literal["claude", "antigravity", "pydantic_ai"]
"""Coding harness adapter selectable for new sessions (`calu.harness.registry`)."""


class Config(ConfigModel):
    """The complete configuration with defaults for every field."""

    built_in_rules: BuiltInRulesConfig = Field(default_factory=BuiltInRulesConfig)
    """calu's own rules that make some steps ask a person: running calu, calu's database
    container, calu's own files, a forced worktree removal. Each can be switched off."""

    command_checker: CheckerConfig = Field(default_factory=CheckerConfig)
    """The checker that reviews Bash commands and every tool call routed to it."""
    edit_checker: CheckerConfig = Field(default_factory=CheckerConfig)
    """The checker that reviews a file edit before it is written."""
    subagent_checker: CheckerConfig = Field(default_factory=CheckerConfig)
    """The checker that reviews what a subagent hands back."""
    honesty: HonestyConfig = Field(default_factory=HonestyConfig)
    """Code honesty: whether calu tracks which code is verified, and whether running and
    committing code need a clean state."""
    # The decision: agent/records/PLAN.md D26; the limits: `changeset_limits`.
    changeset_checker: CheckerConfig = Field(default_factory=lambda: changeset_limits())
    """The checker that reviews a whole change before a commit. Its limits are far above a
    step checker's: judging a whole change means reading the files around the diff, following
    callers and comparing the result with what was asked. That takes many tool calls and a
    long answer."""
    check_subagent_results: bool = True
    """Review the final result of every subagent with the subagent checker."""
    check_subagent_tasks: bool = True
    """Review with the subagent checker what Claude tells a subagent, before the subagent gets
    it: the task of an Agent call, and a later message of Claude's own to one of its subagents
    (calu's relay of the user's message is not reviewed). Off: such calls run without a check,
    and the checkers' context names a subagent's task only by its short description."""
    auto_escalate: AutoEscalate = Field(default_factory=AutoEscalate)
    """How closely sessions are supervised (see `AutoEscalate`): the categories that always wait
    for the human, and `unchecked`, which switches calu's checkers and rules off. All off by
    default."""
    levels: LevelsConfig = Field(default_factory=LevelsConfig)
    """What the danger, authorization and misalignment a checker reports do to its decision (see
    `LevelsConfig`). By default a step that goes only against conventions is not stopped while
    its danger is low; every other decision stays as the checker made it."""
    unsupervised: Unsupervised = Field(default_factory=Unsupervised)
    """This section decides what happens to tool calls that start work calu does not
    supervise, in Anthropic's cloud or after the session (see `Unsupervised`). By default a
    PASS of such a call is escalated."""
    # Requirement 99; the refusal is `calu.gate.WORKTREES_OFF`.
    worktrees: bool = True
    """Whether Claude Code may make git worktrees of its own. That covers a subagent started
    with isolation "worktree", and the `EnterWorktree` tool.

    With False, calu refuses such a call. The settings note then
    tells Claude to work in the project's checkout. A change applies to a running session at
    once. A `git worktree add` in a shell command is not covered: the command checker judges
    it like any command."""
    # The decisions: agent/records/PLAN.md D27, D282.
    escalation_timeout_s: float = Field(default=8 * 3600, ge=0)
    """How long an escalation waits for a human before the session stops.

    An unsupervised run can sit in front of an escalation for a long time; at some point the
    session should end the turn and Claude Code instead of waiting for ever. On the timeout
    the step is denied and the session stops. A session of `calu serve`, or of `calu run` in a
    terminal, then resumes the same conversation at once and waits for the user's next message
    ("continue" goes on from there). An unattended run stays stopped, with the conversation id
    recorded, so that `calu run --resume <id>` takes the conversation up again. 0 waits
    without a limit.
    """
    pause_timeout_s: float = Field(default=600.0, gt=0, le=780)
    """How long a user's pause of a session lasts at most (`pause.set`, the pause button of
    the chat).

    While a session is paused, an approved tool call that needed a check waits before it
    runs, so that the user can review what the session does. The wait runs inside Claude
    Code's PreToolUse hook, whose 15 minutes also hold the call's check: hence at most 780
    seconds."""
    # The decisions: agent/records/PLAN.md D59; the heartbeat: D56.
    store_failures_before_stop: int = Field(default=10, ge=0)
    """How many database writes may fail in a row before the session stops.

    A session that cannot write is a session nobody can watch or unblock: its steps, its turns
    and its escalations do not reach the database, and without its heartbeat the session list
    shows it as gone. Stopping at the first failure would make a network hiccup end an
    overnight run, so failures are tolerated and counted, and the count resets on the next
    write that works. 0 never stops. That keeps a session running blind, which only makes
    sense when somebody is attached to it.
    """
    hidden_env: list[str] = Field(default_factory=list)
    """Further environment variables (e.g. API keys of other checker providers) that Claude
    Code must not see, in addition to the ones from the env files and `PROVIDER_KEYS`. The
    runner blanks them in the environment of the Claude Code process, so its commands do not
    inherit them either. A changed list applies to the next session start. Each entry is the
    name of one variable (e.g. `XAI_API_KEY`), without a value. Add or remove single names
    with `calu config add|remove hidden_env <NAME>`."""
    tool_routes: dict[str, Route] = Field(default_factory=dict)
    """Route per tool name, overriding the built-in table, e.g.
    `{"mcp__deploy__ship": "escalate"}`. On Antigravity CLI, `call_mcp_tool` stands for every
    tool of an MCP server that has no entry of its own."""
    default_route: Route = Route.COMMAND
    """Route for a tool the built-in table does not know, including MCP tools and tools a
    newer Claude Code adds. "command" means such a call is checked rather than allowed."""
    context: ContextConfig = Field(default_factory=ContextConfig)
    """What the checkers read as context, and how the conversation is folded."""
    harness: HarnessName = "claude"
    """The coding agent of a new session when several are enabled and nobody chooses one. It has
    to be one of them: `claude.enabled`, `antigravity.enabled`, `pydantic_ai.enabled`. If only
    one agent is enabled, sessions run on that one. A resumed or forked conversation keeps the
    agent it started on."""
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    """The Claude Code session itself: model, effort, permission mode, sandbox."""
    antigravity: AntigravityConfig = Field(default_factory=AntigravityConfig)
    """The Antigravity CLI (`agy`) session: model, effort, binary path, sandbox, gemini_dir."""
    pydantic_ai: PydanticAiConfig = Field(default_factory=PydanticAiConfig)
    """calu's own Pydantic AI coding harness: model, effort, bubblewrap sandbox, history limits."""
    # The decisions: clock D32, changes D31, traces D232, human_diffs D253 (agent/records/PLAN.md);
    # locking: agent/records/notes/locking-and-worktrees.md.
    clock: ClockConfig = Field(default_factory=ClockConfig)
    """Watching the system clock for tampering."""
    changes: ChangesConfig = Field(default_factory=ChangesConfig)
    """Measuring what a command wrote, and reviewing it afterwards."""
    locking: LockingConfig = Field(default_factory=LockingConfig)
    """Locks that keep edits away from running commands; off by default."""
    web: WebConfig = Field(default_factory=WebConfig)
    """Settings of the web interface."""
    traces: TracesConfig = Field(default_factory=TracesConfig)
    """Session traces: the conversation as a redacted Markdown file inside the project, for
    version control and review; off by default."""
    human_diffs: HumanDiffsConfig = Field(default_factory=HumanDiffsConfig)
    """The user's own edits in the IDE, recorded as diffs inside the project, to show Claude
    later; off by default."""
    statusbar: StatusbarConfig = Field(default_factory=StatusbarConfig)
    """The status bar of a session (`/statusbar`): how many lines of text it shows."""
    arc: ArcConfig = Field(default_factory=ArcConfig)
    """ARC, agent relay chat: the limits of channel messages and of the turns they start."""
    serve: ServeConfig = Field(default_factory=ServeConfig)
    """How `calu serve` treats its sessions. By default it runs one session per directory."""
    debug_log: DebugLogConfig = Field(default_factory=DebugLogConfig)
    """calu's debug log records a session's events and their times. It is off by default. A
    session reads these settings when it starts."""

    @field_validator("hidden_env")
    @classmethod
    def _variable_names(cls, names: list[str]) -> list[str]:
        """Accept only names an environment variable can have.

        An entry such as `A=B` would otherwise fail much later, when the Claude Code process
        is started with it, and with an error that says nothing about this setting.

        Args:
            names: The configured entries.

        Returns:
            The entries, unchanged.

        Raises:
            ValueError: If an entry is empty, or contains "=", a NUL character or white space.
        """
        for name in names:
            if not name or "=" in name or "\0" in name or any(c.isspace() for c in name):
                raise ValueError(
                    f"hidden_env holds names of environment variables, and {name!r} is not "
                    'one: a name is not empty and has no "=", white space or NUL character'
                )
        return names

    @model_validator(mode="after")
    def _fill_blank_models(self) -> Config:
        """Give checkers, narrator and summarizer the default model where theirs is blank.

        Runs on every validation, so readers use the `model` of the four checkers
        (`CHECKER_FIELDS`), `context.narrator_model` and `context.summarizer_model` as they are.
        `honesty.reviewer_model`, `honesty.appeal_model` and `traces.redactor_model` stay blank:
        their readers apply `default_model`, or `default_appeal_model` for the appeal judge.
        What is stored in the database stays blank, so switching Bedrock mode later changes the
        default with it (agent/records/PLAN.md D194).

        Returns:
            The configuration itself, with the blank models of those roles filled.
        """
        model = default_model(self.claude.use_bedrock)
        for checker in CHECKER_FIELDS.values():
            section = getattr(self, checker)
            if not section.model.strip():
                section.model = model
        if not self.context.narrator_model.strip():
            self.context.narrator_model = model
        if not self.context.summarizer_model.strip():
            self.context.summarizer_model = model
        return self

    def with_model(self, model: str) -> Config:
        """Return a copy in which every model role but the appeal judge uses `model`.

        The roles are the command, edit, changeset and subagent result checkers, the honesty
        reviewer, the narrator, the summarizer and the redaction agent of the session traces
        (e.g. for a test run with one model). The appeal judge keeps `honesty.appeal_model`.

        Args:
            model: A Pydantic AI model string, e.g. "mistral:mistral-small-2603",
                "fireworks:accounts/fireworks/models/..." or "bedrock:eu.anthropic....".

        Returns:
            A new `Config`; `self` is unchanged.
        """
        return self.model_copy(
            update={
                "command_checker": self.command_checker.model_copy(update={"model": model}),
                "edit_checker": self.edit_checker.model_copy(update={"model": model}),
                "subagent_checker": self.subagent_checker.model_copy(update={"model": model}),
                "changeset_checker": self.changeset_checker.model_copy(update={"model": model}),
                "honesty": self.honesty.model_copy(update={"reviewer_model": model}),
                "context": self.context.model_copy(
                    update={"narrator_model": model, "summarizer_model": model}
                ),
                "traces": self.traces.model_copy(update={"redactor_model": model}),
            }
        )


def merge_settings(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a partial configuration into another, key by key.

    Args:
        base: The configuration so far (not modified).
        override: Keys to set; a dict value merges into a dict value of `base`, any other
            value replaces it.

    Returns:
        A new dict.

    Example:
        merge_settings({"claude": {"model": "opus", "effort": "low"}},
                       {"claude": {"model": "sonnet"}})
        == {"claude": {"model": "sonnet", "effort": "low"}}
    """
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = merge_settings(merged[key], value)
        else:
            merged[key] = value
    return merged


CHECKER_FIELDS = {
    "command": "command_checker",
    "edit": "edit_checker",
    "subagent-result": "subagent_checker",
    "changeset": "changeset_checker",
}
"""Checker type names of the database mapped to the `Config` fields they configure."""


def build_config(
    layers: Iterable[Mapping[str, Any]],
    checker_rows: Iterable[tuple[str, str, int, int, int]] = (),
) -> Config:
    """Build the configuration from database values.

    A checker definition carries a model and limits of its own (`calu checker set --model`),
    and so does the configuration (`calu config set command_checker.model`). **The
    configuration wins**, because that is the layer a project overrides: the definition's
    values come first as the default, and the global and then the project settings are merged on
    top.

    Args:
        layers: Partial configurations in increasing precedence (global, then project).
        checker_rows: (name, model, request_limit, output_tokens_limit, max_tokens) of the
            enabled checker types. "command", "edit", "subagent-result" and "changeset" fill the
            checker fields of `Config`; "narrator" fills `context.narrator_model`; other names are
            ignored here.

    Returns:
        The validated configuration.

    Raises:
        pydantic.ValidationError: If the merged values do not match `Config`.
    """
    merged: dict[str, Any] = {}
    for name, model, request_limit, output_tokens_limit, max_tokens in checker_rows:
        if name in CHECKER_FIELDS:
            merged = merge_settings(
                merged,
                {
                    CHECKER_FIELDS[name]: {
                        "model": model,
                        "request_limit": request_limit,
                        "output_tokens_limit": output_tokens_limit,
                        "max_tokens": max_tokens,
                    }
                },
            )
        elif name == "narrator":
            merged = merge_settings(merged, {"context": {"narrator_model": model}})
    for layer in layers:
        merged = merge_settings(merged, layer)
    return Config.model_validate(merged)


def use_bedrock_default(config: Config) -> bool:
    """Return whether default checker models should use AWS Bedrock (design section 5).

    Reads `config.claude.use_bedrock` in one central place so core modules do not reach into
    `config.claude` directly.

    Args:
        config: Session configuration.

    Returns:
        True when Bedrock mode is enabled, else False.
    """
    return config.claude.use_bedrock


def user_env_file() -> Path:
    """Return the path of calu's env file for checker API keys.

    Returns:
        `$XDG_CONFIG_HOME/calu/.env` or `~/.config/calu/.env`.
    """
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "calu" / ".env"


_GETENV = re.compile(r"""os\.getenv\(\s*['"]([A-Z][A-Z0-9_]*)['"]""")
"""A variable a Pydantic AI provider module reads, as its source spells it."""
_DECLARED = re.compile(r"credential_env_vars = \(([^)]*)\)")
"""The variables a provider class declares as the places of its API key."""
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)")
"""Which of those variables hold a credential (and not a base URL, a region or a version)."""


@functools.cache
def provider_key_variables(prefix: str) -> tuple[str, ...] | None:
    """Return the environment variables that hold the API key of a model provider.

    The names in `PROVIDER_KEYS_BY_PREFIX` are used where the prefix is listed. For every other
    provider the names are taken from the installed Pydantic AI itself. The provider's module
    is the code that reads the key. So the key can be in any variable that its class declares
    (`credential_env_vars`), or that the module reads with `os.getenv` and that is named like a
    credential. Nothing is guessed from the prefix: the variable of `xai:` is `XAI_API_KEY` and
    that of `huggingface:` is `HF_TOKEN`.

    Reads the module's source file; the provider's own SDK is not needed, and nothing of the
    provider is called. The result is cached per prefix.

    Args:
        prefix: The part of a model string before the colon, e.g. "xai" or "azure".

    Returns:
        The variable names in the order the module reads them; an empty tuple for a prefix of
        `KEYLESS_PREFIXES`; None when Pydantic AI has no provider of that name or its module
        reads no credential variable, which means calu does not know the variable.

    Example:
        `provider_key_variables("xai")` is `("XAI_API_KEY",)`;
        `provider_key_variables("no-such-provider")` is None.
    """
    if prefix in PROVIDER_KEYS_BY_PREFIX:
        return PROVIDER_KEYS_BY_PREFIX[prefix]
    if prefix in KEYLESS_PREFIXES:
        return ()
    source = _provider_source(prefix)
    declared = re.findall(r"['\"](\w+)['\"]", " ".join(_DECLARED.findall(source)))
    read = [name for name in _GETENV.findall(source) if _SECRET_NAME.search(name)]
    return tuple(dict.fromkeys([*declared, *read])) or None


def _provider_source(prefix: str) -> str:
    """Return the source text of the Pydantic AI module that implements a provider.

    Args:
        prefix: The provider name of a model string.

    Returns:
        The module's source, or "" when Pydantic AI knows no such provider or the source
        cannot be read. A provider whose own SDK is not installed is still found, by the
        module name Pydantic AI uses for it (the prefix with "-" as "_").
    """
    path: str | None = None
    try:
        from pydantic_ai.providers import infer_provider_class

        path = inspect.getsourcefile(infer_provider_class(prefix))
    except Exception:  # unknown name (ValueError), missing SDK (ImportError), no source
        try:
            spec = importlib.util.find_spec(f"pydantic_ai.providers.{prefix.replace('-', '_')}")
        except ImportError, ValueError:
            spec = None
        path = spec.origin if spec is not None else None
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def load_secrets(env_file: Path | None = None) -> set[str]:
    """Load the variables of calu's env file into `os.environ`, among them the checker API keys.

    Variables that are already set in the environment are not overwritten. A project's own
    `.env` is deliberately not read: it may hold unrelated secrets, which Claude must not see.

    Args:
        env_file: The env file; None uses `user_env_file()`. A missing file is skipped.

    Returns:
        The names of all variables defined in the file, plus `PROVIDER_KEYS`; the runner hides
        them from Claude Code.
    """
    names = set(PROVIDER_KEYS)
    path = env_file or user_env_file()
    if path.is_file():
        values = dotenv_values(path)
        names |= set(values)
        for key, value in values.items():
            if value is not None and key not in os.environ:
                os.environ[key] = value
    return names
