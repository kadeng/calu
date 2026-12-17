"""A reference index backed by the standalone `codalu` worker (`lib/codalu`).

Unlike a language server, `codalu` parses Python, TypeScript, JavaScript and Rust directly
without starting a type checker or importing project code. It keeps immutable checkout views
over one long-lived `codalu serve` subprocess and answers:

- `referrers(unit)` and `resolve(place, unit)` (`ReferenceIndex` and `Resolver`), so it can
  plug straight into `CombinedIndex` or run alongside an existing index in shadow (`track`) mode.
- `impact_details(unit)` for Codalu-specific results: `on_definition` targets for decorators,
  live obligations, unjudged structural `protocol_matches`, and `coverage_gaps`.
- `diff_views(old_view, new_view)` for changed units, re-export/base swaps, added or removed
  obligations, new `protocol_matches`, and `protocol_unmatches` (classes that stopped matching
  a protocol they previously fulfilled).

Safety:
- Starts `codalu serve` through `calu.refindex.launch.confined` by default (dropping Calu's
  API keys and secrets, running as the session user, and confining in bubblewrap when
  available) with stderr discarded.
- Refuses to execute an agent-writable binary located inside the checkout unless the launch
  is sandboxed or explicitly opted in.
- Releases superseded view handles (`release`) so long-running sessions do not accumulate
  snapshots in memory.
- `referrers` and `resolve` never raise when the binary is missing, times out, or stops.
  They degrade to `complete=False` and `Resolution.UNKNOWN` so the word search and judge keep
  full coverage.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Timer
from typing import Any, Literal

import anyio

from calu.refindex.launch import Launch, Launcher, confined
from calu.refindex.model import (
    PLACE_TEXT_CHARS,
    Place,
    ReferenceIndex,
    Referrers,
    Resolution,
    Unit,
)

ProtocolVerdict = Literal["bound", "unrelated"]
"""Outcome of judging whether a structurally matching class implements a named protocol."""

DEFAULT_REQUEST_TIMEOUT_S = 60.0
"""Longest one JSON-RPC request to `codalu serve` may take before the worker is stopped."""

DEFAULT_MAX_RETAINED_VIEWS = 8
"""Maximum number of caller-pinned view handles retained before evicting the oldest handle."""

_MAX_LINE_FILE_BYTES = 4_000_000
"""Skip reading `Place.text` from files larger than this."""

_GIT_EXCLUDE_TIMEOUT_S = 10.0
"""Longest wait when asking git for ignored directories to exclude from disk scans."""

_FALLBACK_EXCLUDES: tuple[str, ...] = (
    ".venv",
    "venv",
    "node_modules",
    "target",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "__pycache__",
    ".claude",
    ".codex",
    ".idea",
    ".vscode",
)
"""Default directory exclusions used when git ignored-directory discovery is unavailable."""


class CodaluError(Exception):
    """The `codalu` worker is missing, failed, timed out, or returned invalid JSON."""


def find_codalu_binary(
    explicit: str = "",
    *,
    allow_workspace_build: bool = False,
) -> Path | None:
    """Locate the `codalu` executable without running it.

    Checks, in order: an explicit path, the `CODALU` environment variable, and `PATH`.
    Workspace-local builds under `lib/codalu/target/{release,debug}/codalu` are only
    considered when `allow_workspace_build=True`, because a supervised agent can overwrite
    build outputs inside the checkout.

    Args:
        explicit: Optional configured executable path.
        allow_workspace_build: Whether to fall back to `lib/codalu/target/{release,debug}/codalu`.

    Returns:
        Path to an executable file, or None if none was found.
    """
    candidates: list[Path] = []
    if explicit.strip():
        candidates.append(Path(explicit.strip()).expanduser())
    env_path = os.environ.get("CODALU", "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())
    on_path = shutil.which("codalu")
    if on_path:
        candidates.append(Path(on_path))
    if allow_workspace_build:
        repo_root = Path(__file__).resolve().parents[3]
        candidates.append(repo_root / "lib" / "codalu" / "target" / "release" / "codalu")
        candidates.append(repo_root / "lib" / "codalu" / "target" / "debug" / "codalu")
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def is_workspace_binary(executable: Path, root: Path) -> bool:
    """Report whether `executable` lies inside `root` (and is therefore agent-writable).

    Args:
        executable: Resolved or relative path to the `codalu` executable.
        root: Checkout root directory.

    Returns:
        True when `executable.resolve()` is inside `root.resolve()`.
    """
    try:
        executable.resolve().relative_to(root.resolve())
    except OSError, ValueError:
        return False
    return True


def discover_excludes(root: Path, *, nested: Sequence[str] = ()) -> tuple[str, ...]:
    """Compute checkout-relative paths to exclude from `codalu`'s disk scan.

    Because `codalu` disables `.gitignore` and hidden-directory filters by design,
    callers must exclude gitignored directories (such as `.venv`, `node_modules`,
    `target`, and hidden caches) and any nested git worktrees.

    Side effects: runs `git ls-files --others --ignored --exclude-standard --directory`
    in `root` with a bounded timeout; falls back to `_FALLBACK_EXCLUDES` if git is
    unavailable or `root` is not a git checkout. Never raises.

    Args:
        root: Checkout root directory.
        nested: Optional checkout-relative nested worktree directories to exclude.

    Returns:
        Sorted, deduplicated tuple of checkout-relative exclusion paths.
    """
    found: set[str] = {entry.strip("/") for entry in nested if entry.strip("/.")}
    try:
        done = subprocess.run(
            [
                "git",
                "ls-files",
                "-z",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--directory",
            ],
            cwd=root,
            capture_output=True,
            timeout=_GIT_EXCLUDE_TIMEOUT_S,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        done = None
    if done is not None and done.returncode == 0:
        for raw in os.fsdecode(done.stdout).split("\0"):
            cleaned = raw.rstrip("/")
            if cleaned and not cleaned.startswith(".git"):
                found.add(cleaned)
    else:
        for name in _FALLBACK_EXCLUDES:
            if (root / name).exists():
                found.add(name)
    return tuple(sorted(found))


def _is_blocking_gap(gap: Mapping[str, Any]) -> bool:
    """Decide whether a single Codalu coverage gap makes the view incomplete for dismissals.

    Localized `hand_over` budget caps (without an I/O error) remain recorded on
    `CodaluImpact.coverage_gaps` for inspection, but do not invalidate unrelated
    `ruled_out` answers across the checkout. Parse errors, I/O errors, skipped symlinks,
    and missing dependencies stay blocking.

    Args:
        gap: One coverage gap dictionary from Codalu.

    Returns:
        True when the gap should mark `complete=False`.
    """
    return gap.get("io") is not None or gap.get("scope") != "hand_over"


@dataclass(frozen=True)
class _SiteSpan:
    """Exact source span of one Codalu site, used for column-aware `resolve()` matching."""

    path: str
    """Checkout-relative file path using `/` separators."""
    line: int
    """1-based inclusive start line."""
    column: int
    """0-based UTF-8 byte start column."""
    end_line: int
    """1-based inclusive end line."""
    end_column: int
    """0-based exclusive UTF-8 byte end column."""

    def contains(self, place: Place) -> bool:
        """Report whether `place` falls within this site's line and column range.

        Args:
            place: Candidate occurrence from word search (`column` is 0-based start of name,
                or negative when unknown).

        Returns:
            True when `place` points inside this site's source span.
        """
        if place.path.replace("\\", "/") != self.path:
            return False
        if not (self.line <= place.line <= self.end_line):
            return False
        if place.column < 0:
            return True
        if self.line == self.end_line:
            end = self.end_column if self.end_column > self.column else self.column + 1
            return self.column <= place.column < end
        if place.line == self.line:
            return place.column >= self.column
        if place.line == self.end_line:
            return place.column < self.end_column if self.end_column > 0 else True
        return True


@dataclass(frozen=True)
class ProtocolMatch:
    """One unjudged structural match between a concrete class and a named protocol."""

    provider: str
    """Qualified ID of the concrete class."""
    protocol: str
    """Qualified ID of the named protocol."""
    path: str
    """Checkout-relative file defining `provider`."""
    content_hash: str
    """Content digest of `path` in the view."""
    start: int
    """Start byte offset of `provider` in `path`."""
    end: int
    """End byte offset of `provider` in `path`."""
    methods: tuple[dict[str, Any], ...] = ()
    """Matched member pairs (`member`, `implementation`, `declaration`)."""


@dataclass(frozen=True)
class ProtocolUnmatch:
    """One class that matched a named protocol in `old_view` and stopped matching in `new_view`."""

    provider: str
    """Qualified ID of the class that decoupled."""
    protocol: str
    """Qualified ID of the protocol it stopped matching."""
    was_bound: bool
    """True when the pair was explicitly bound before the edit (not merely pending)."""
    mismatched_members: tuple[str, ...] = ()
    """Names of protocol members that are now missing or have incompatible call shapes."""


@dataclass(frozen=True)
class CodaluImpact:
    """Full Codalu impact answer for one unit, including protocol and decorator evidence."""

    view: str
    """Codalu view ID the query ran against."""
    target: str
    """Resolved Codalu unit ID, or "" if the unit wasn't found in the view."""
    referrers: tuple[Place, ...] = ()
    """Places Codalu confirmed as reaching or covered by a live obligation."""
    unclear: tuple[Place, ...] = ()
    """Places Codalu marked `unknown` (all require LLM review or prefiltering)."""
    ruled_out: tuple[Place, ...] = ()
    """Places Codalu ruled out with type or scope evidence."""
    covered: tuple[Place, ...] = ()
    """Places dispatched through a base or protocol with a live obligation."""
    decorated_units: tuple[str, ...] = ()
    """Qualified unit IDs tagged via `on_definition` when `target` is a decorator."""
    obligations: tuple[dict[str, Any], ...] = ()
    """Raw obligation records returned for `target`."""
    protocol_matches: tuple[ProtocolMatch, ...] = ()
    """Pending structural protocol matches relevant to `target`."""
    coverage_gaps: tuple[dict[str, Any], ...] = ()
    """Coverage gaps reported on the queried view(s)."""
    complete: bool = True
    """False when `codalu` failed, missed the unit, or reported blocking coverage gaps."""
    problem: str = ""
    """Human-readable summary when `complete` is False."""
    _referrer_spans: tuple[_SiteSpan, ...] = field(default=(), repr=False, compare=False)
    _unclear_spans: tuple[_SiteSpan, ...] = field(default=(), repr=False, compare=False)
    _ruled_out_spans: tuple[_SiteSpan, ...] = field(default=(), repr=False, compare=False)


@dataclass(frozen=True)
class CodaluChanges:
    """Structured diff between two immutable Codalu views."""

    old_view: str
    """Previous view ID."""
    new_view: str
    """Newer view ID."""
    changed_units: tuple[dict[str, Any], ...] = ()
    """Units whose hash or presence changed between the two views."""
    bindings: tuple[dict[str, Any], ...] = ()
    """Re-export, import alias, or base-class lookup changes."""
    added_obligations: tuple[dict[str, Any], ...] = ()
    """Obligations newly present or upgraded in `new_view`."""
    removed_obligations: tuple[dict[str, Any], ...] = ()
    """Obligations dropped or downgraded in `new_view`."""
    protocol_matches: tuple[ProtocolMatch, ...] = ()
    """New unjudged structural protocol matches appearing in `new_view`."""
    protocol_unmatches: tuple[ProtocolUnmatch, ...] = ()
    """Classes that stopped matching a protocol between `old_view` and `new_view`."""


@dataclass(frozen=True)
class ShadowComparison:
    """Side-by-side comparison of Calu's baseline reference index and `CodaluIndex`."""

    unit: Unit
    """Unit queried in both indexes."""
    baseline_places: frozenset[tuple[str, int]]
    """`(path, line)` pairs returned by the baseline index (`referrers` | `unclear`)."""
    codalu_places: frozenset[tuple[str, int]]
    """`(path, line)` pairs returned by Codalu (`referrers` | `unclear`)."""
    only_in_baseline: tuple[tuple[str, int], ...]
    """Sorted `(path, line)` pairs present only in the baseline index."""
    only_in_codalu: tuple[tuple[str, int], ...]
    """Sorted `(path, line)` pairs present only in Codalu."""
    baseline_ms: float
    """Elapsed wall time of the baseline query in milliseconds."""
    codalu_ms: float
    """Elapsed wall time of the Codalu query in milliseconds."""
    codalu_complete: bool
    """Whether Codalu answered without errors or blocking coverage gaps."""
    codalu_problem: str = ""
    """Failure or gap summary from Codalu, if any."""
    pending_protocols: tuple[ProtocolMatch, ...] = ()
    """Pending structural protocol matches surfaced by Codalu for this unit."""
    codalu_ruled_out: frozenset[tuple[str, int]] = frozenset()
    """`(path, line)` pairs Codalu explicitly marked `ruled_out`."""
    codalu_unknown: frozenset[tuple[str, int]] = frozenset()
    """`(path, line)` pairs Codalu marked `unknown`."""
    codalu_covered: frozenset[tuple[str, int]] = frozenset()
    """`(path, line)` pairs Codalu marked `covered`."""
    baseline_only_ruled_out: tuple[tuple[str, int], ...] = ()
    """Places in `only_in_baseline` that Codalu explicitly marked `ruled_out`."""
    baseline_only_omitted: tuple[tuple[str, int], ...] = ()
    """Places in `only_in_baseline` for which Codalu emitted no site at all."""


@dataclass(frozen=True)
class _CachedVerdict:
    """Internal entry stored by `ProtocolVerdictCache`."""

    provider_hash: str
    protocol_hash: str
    verdict: ProtocolVerdict
    provider_path: str = ""
    protocol_path: str = ""


@dataclass
class ProtocolVerdictCache:
    """In-memory cache of LLM oracle verdicts for `(provider, protocol)` pairs.

    Each entry optionally remembers the file paths and content hashes of the provider
    and protocol so a later edit to either file automatically invalidates a stale verdict.
    """

    _entries: dict[tuple[str, str], _CachedVerdict] = field(default_factory=dict, repr=False)

    def get(
        self,
        provider: str,
        protocol: str,
        *,
        provider_hash: str = "",
        protocol_hash: str = "",
    ) -> ProtocolVerdict | None:
        """Look up a cached oracle verdict for `(provider, protocol)`.

        Args:
            provider: Qualified class ID.
            protocol: Qualified protocol ID.
            provider_hash: Current content hash of the provider file, or "" to ignore.
            protocol_hash: Current content hash of the protocol file, or "" to ignore.

        Returns:
            `"bound"`, `"unrelated"`, or None if absent or invalidated by a hash change.
        """
        entry = self._entries.get((provider, protocol))
        if entry is None:
            return None
        if provider_hash and entry.provider_hash and entry.provider_hash != provider_hash:
            return None
        if protocol_hash and entry.protocol_hash and entry.protocol_hash != protocol_hash:
            return None
        return entry.verdict

    def put(
        self,
        provider: str,
        protocol: str,
        verdict: ProtocolVerdict,
        *,
        provider_hash: str = "",
        protocol_hash: str = "",
        provider_path: str = "",
        protocol_path: str = "",
    ) -> None:
        """Store an oracle verdict for `(provider, protocol)`.

        Args:
            provider: Qualified class ID.
            protocol: Qualified protocol ID.
            verdict: `"bound"` if the class implements the protocol, `"unrelated"` otherwise.
            provider_hash: Optional content hash of the provider file.
            protocol_hash: Optional content hash of the protocol file.
            provider_path: Optional checkout-relative path of the provider file.
            protocol_path: Optional checkout-relative path of the protocol file.
        """
        self._entries[provider, protocol] = _CachedVerdict(
            provider_hash=provider_hash,
            protocol_hash=protocol_hash,
            verdict=verdict,
            provider_path=provider_path.replace("\\", "/"),
            protocol_path=protocol_path.replace("\\", "/"),
        )

    def forget_provider(self, provider: str) -> None:
        """Drop all cached verdicts for `provider` (for example after a `ProtocolUnmatch`).

        Args:
            provider: Qualified class ID whose cached verdicts should be cleared.
        """
        stale = [key for key in self._entries if key[0] == provider]
        for key in stale:
            del self._entries[key]

    def bindings(
        self,
        *,
        file_hashes: Mapping[str, str] | None = None,
        include_excluded: bool = True,
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Export cached verdicts in Codalu's `declared_bindings`/`excluded_bindings` format.

        When `file_hashes` is supplied, entries whose recorded `provider_hash` or
        `protocol_hash` does not match the current hash for their file path are omitted
        so stale verdicts are never sent to Codalu.

        Args:
            file_hashes: Optional map of checkout-relative file path to current content hash.
            include_excluded: When False, omit all `"unrelated"` exclusions.

        Returns:
            Pair `(declared_bindings, excluded_bindings)` sorted by `(provider, protocol)`.
        """
        declared: list[dict[str, str]] = []
        excluded: list[dict[str, str]] = []
        for (provider, protocol), entry in sorted(self._entries.items()):
            if file_hashes is not None:
                if entry.provider_hash and entry.provider_path:
                    current = file_hashes.get(entry.provider_path)
                    if current is not None and current != entry.provider_hash:
                        continue
                if entry.protocol_hash and entry.protocol_path:
                    current = file_hashes.get(entry.protocol_path)
                    if current is not None and current != entry.protocol_hash:
                        continue
            row = {"provider": provider, "protocol": protocol}
            if entry.verdict == "bound":
                declared.append(row)
            elif include_excluded:
                excluded.append(row)
        return declared, excluded


class _Worker:
    """Synchronous JSON-RPC 2.0 client over one `codalu serve` child process."""

    def __init__(
        self,
        executable: Path,
        root: Path,
        request_timeout_s: float,
        launcher: Launcher,
        *,
        allow_unsandboxed_workspace_binary: bool = False,
    ) -> None:
        """Start `codalu serve` with private stdin/stdout pipes and discarded stderr.

        Args:
            executable: Path to the `codalu` binary.
            root: Checkout root passed to `launcher`.
            request_timeout_s: Per-request wall-clock timeout in seconds.
            launcher: Function deciding user, environment, and sandbox for the child process.
            allow_unsandboxed_workspace_binary: Allow starting a binary inside `root` even
                when `launcher` could not start a bubblewrap sandbox (for tests only).

        Raises:
            CodaluError: Refused untrusted workspace binary or starting the subprocess failed.
        """
        self.request_timeout_s = request_timeout_s
        self.sequence = 0
        self.launch: Launch = launcher((str(executable), "serve"), root)
        if (
            is_workspace_binary(executable, root)
            and not self.launch.sandboxed
            and not allow_unsandboxed_workspace_binary
        ):
            reason = self.launch.note or "sandbox disabled"
            raise CodaluError(
                f"refused to run workspace-local codalu binary without sandbox ({reason})"
            )
        try:
            self.child = subprocess.Popen(
                self.launch.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
                **self.launch.options,
            )
        except OSError as exc:
            raise CodaluError(f"failed to start codalu: {exc}") from exc

    def alive(self) -> bool:
        """Check whether the child process is still running.

        Returns:
            True when the subprocess has not exited.
        """
        return self.child.poll() is None

    def close(self) -> None:
        """Close pipes and reap the child process."""
        for pipe in (self.child.stdin, self.child.stdout):
            if pipe is not None:
                with suppress(OSError):
                    pipe.close()
        if self.child.poll() is None:
            with suppress(OSError):
                self.child.terminate()
            try:
                self.child.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                with suppress(OSError):
                    self.child.kill()
                with suppress(OSError):
                    self.child.wait(timeout=3.0)

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one JSON-RPC 2.0 request and return its result dictionary.

        Args:
            method: Worker method name (`open`, `view`, `release`, `impact`, `changes`, ...).
            params: JSON-serializable parameters dictionary.

        Returns:
            The `result` object from the worker's JSON-RPC reply.

        Raises:
            CodaluError: Timeout, broken pipe, malformed reply, or worker error.
        """
        timed_out = False

        def _expire() -> None:
            """Stop the worker when a single request exceeds `request_timeout_s`."""
            nonlocal timed_out
            timed_out = True
            with suppress(OSError):
                self.child.kill()

        timer = Timer(self.request_timeout_s, _expire) if self.request_timeout_s > 0 else None
        if timer is not None:
            timer.daemon = True
            timer.start()
        try:
            return self._exchange(method, params)
        except (OSError, ValueError) as exc:
            if timed_out:
                raise CodaluError(
                    f"codalu request '{method}' timed out after {self.request_timeout_s:.1f}s"
                ) from exc
            raise CodaluError(f"codalu request '{method}' failed: {exc}") from exc
        finally:
            if timer is not None:
                timer.cancel()

    def _exchange(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Write one request line and read one matching reply line.

        Args:
            method: JSON-RPC method name.
            params: Request parameters dictionary.

        Returns:
            Decoded `result` dictionary.

        Raises:
            CodaluError: Missing pipes, EOF, mismatched envelope, or RPC error payload.
        """
        if self.child.stdin is None or self.child.stdout is None:
            raise CodaluError("codalu stdio pipes are closed")
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}
        self.child.stdin.write(json.dumps(payload) + "\n")
        self.child.stdin.flush()
        line = self.child.stdout.readline()
        if not line:
            raise CodaluError("codalu exited without replying")
        reply = json.loads(line)
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or reply.get("id") != self.sequence
        ):
            raise CodaluError("unexpected JSON-RPC envelope from codalu")
        if "error" in reply:
            raise CodaluError(str(reply["error"]))
        result = reply.get("result")
        if not isinstance(result, dict):
            raise CodaluError("missing result object from codalu")
        return result


def _parse_protocol_match(row: Mapping[str, Any]) -> ProtocolMatch:
    """Convert one raw JSON `protocol_matches` item into a `ProtocolMatch`.

    Args:
        row: Dictionary from Codalu's `protocol_matches` array.

    Returns:
        Typed `ProtocolMatch` record.
    """
    return ProtocolMatch(
        provider=str(row.get("provider", "")),
        protocol=str(row.get("protocol", "")),
        path=str(row.get("path", "")),
        content_hash=str(row.get("content_hash", "")),
        start=int(row.get("start", 0)),
        end=int(row.get("end", 0)),
        methods=tuple(row.get("methods", ())),
    )


def _parse_protocol_unmatch(row: Mapping[str, Any]) -> ProtocolUnmatch:
    """Convert one raw JSON `protocol_unmatches` item into a `ProtocolUnmatch`.

    Args:
        row: Dictionary from Codalu's `protocol_unmatches` array.

    Returns:
        Typed `ProtocolUnmatch` record.
    """
    return ProtocolUnmatch(
        provider=str(row.get("provider", "")),
        protocol=str(row.get("protocol", "")),
        was_bound=bool(row.get("was_bound", False)),
        mismatched_members=tuple(str(m) for m in row.get("mismatched_members", ())),
    )


def _read_line(root: Path, rel_path: str, line_no: int, cache: dict[str, list[str]]) -> str:
    r"""Read one stripped source line (bounded by `PLACE_TEXT_CHARS`) with a per-call cache.

    Splits on `\n` only so line numbers match Codalu's byte-offset line table even if a
    file contains form-feed or Unicode line separators.

    Args:
        root: Checkout root directory.
        rel_path: Checkout-relative file path.
        line_no: 1-based line number.
        cache: Map of `rel_path` to split lines reused within one query.

    Returns:
        Stripped line text, or "" if the file can't be read or `line_no` is out of range.
    """
    lines = cache.get(rel_path)
    if lines is None:
        full = root / rel_path
        try:
            if full.stat().st_size > _MAX_LINE_FILE_BYTES:
                lines = []
            else:
                lines = full.read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError:
            lines = []
        cache[rel_path] = lines
    if 1 <= line_no <= len(lines):
        return lines[line_no - 1].rstrip("\r").strip()[:PLACE_TEXT_CHARS]
    return ""


def _offset_to_line(root: Path, rel_path: str, byte_offset: int) -> int:
    """Convert a UTF-8 byte offset into a 1-based line number (fallback for older binaries).

    Args:
        root: Checkout root directory.
        rel_path: Checkout-relative file path.
        byte_offset: 0-based UTF-8 byte offset.

    Returns:
        1-based line number, or 0 if the file cannot be read.
    """
    try:
        data = (root / rel_path).read_bytes()
    except OSError:
        return 0
    return data[: max(0, byte_offset)].count(b"\n") + 1


def _format_gaps(gaps: Sequence[Mapping[str, Any]]) -> str:
    """Summarize blocking Codalu coverage gaps into a short problem message.

    Args:
        gaps: Blocking coverage gap dictionaries from Codalu.

    Returns:
        Empty string when `gaps` is empty, otherwise a concise summary.
    """
    if not gaps:
        return ""
    sample = ", ".join(
        f"{g.get('path', '?')}: {g.get('cause') or g.get('io') or 'gap'}" for g in gaps[:3]
    )
    extra = f" (+{len(gaps) - 3} more)" if len(gaps) > 3 else ""
    return f"codalu coverage gaps: {sample}{extra}"


@dataclass
class CodaluIndex:
    """Reference index and resolver backed by one long-lived `codalu serve` process.

    Implements both `ReferenceIndex` and `Resolver` so it can serve as the fast stage of
    `CombinedIndex`, run standalone, or run in shadow (`track`) mode alongside Calu's
    existing search. Blocking subprocess I/O always runs in a worker thread.
    """

    root: Path
    """Checkout directory to index."""
    binary: Path | None = None
    """Path to the `codalu` executable; None locates it via `find_codalu_binary()`."""
    analysis: tuple[str, ...] = ()
    """Optional checkout-relative directories to analyze; empty indexes the whole checkout."""
    judgement: tuple[str, ...] = ()
    """Optional checkout-relative directories whose callers are reported; empty means all."""
    source_roots: tuple[str, ...] = ()
    """Optional checkout-relative Python source roots (for example `("src",)`)."""
    test_roots: tuple[str, ...] = ()
    """Optional checkout-relative test roots."""
    search_roots: tuple[str, ...] = ()
    """Optional third-party package/stub roots loaded on demand."""
    exclude: tuple[str, ...] = ()
    """Checkout-relative paths excluded from indexing."""
    nested: Sequence[str] = ()
    """Checkout-relative nested git worktrees excluded from indexing."""
    auto_scope: bool = True
    """When True and `exclude`/`analysis` are omitted, auto-discover gitignored exclusions."""
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S
    """Per-request timeout in seconds."""
    launcher: Launcher | None = None
    """Process launcher (`calu.refindex.launch.confined` by default)."""
    allow_unsandboxed_workspace_binary: bool = False
    """Allow running a binary inside `root` without bubblewrap (for local tests only)."""
    apply_exclusions: bool = False
    """Send cached `"unrelated"` verdicts as `excluded_bindings` (off until oracle validated)."""
    max_retained_views: int = DEFAULT_MAX_RETAINED_VIEWS
    """Maximum caller-pinned handles kept live before releasing the oldest one."""
    verdicts: ProtocolVerdictCache = field(default_factory=ProtocolVerdictCache)
    """Cached protocol oracle verdicts supplied on `open` and `view`."""
    _lock: anyio.Lock = field(default_factory=anyio.Lock, init=False, repr=False)
    _worker: _Worker | None = field(default=None, init=False, repr=False)
    _view: str | None = field(default=None, init=False, repr=False)
    _pinned_views: list[str] = field(default_factory=list, init=False, repr=False)
    _view_gaps: tuple[dict[str, Any], ...] = field(default=(), init=False, repr=False)
    _view_file_hashes: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _impact_cache: dict[tuple[str, Unit], CodaluImpact] = field(
        default_factory=dict, init=False, repr=False
    )

    def _effective_excludes(self) -> list[str]:
        """Compute the final exclusion list combining explicit, nested, and discovered entries.

        Returns:
            Sorted list of checkout-relative exclusion paths.
        """
        combined: set[str] = {entry.strip("/") for entry in self.exclude if entry.strip("/.")}
        combined.update(entry.strip("/") for entry in self.nested if entry.strip("/."))
        if self.auto_scope and not self.analysis and not self.exclude:
            combined.update(discover_excludes(self.root, nested=self.nested))
        return sorted(combined)

    def _effective_source_roots(self) -> list[str]:
        """Return configured `source_roots`, or `["src"]` when `auto_scope` sees a `src/` layout.

        Returns:
            List of checkout-relative source roots (empty to default to checkout root).
        """
        if self.source_roots:
            return list(self.source_roots)
        if self.auto_scope and (self.root / "src").is_dir():
            return ["src"]
        return []

    def _current_bindings(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Export hash-validated protocol bindings respecting `apply_exclusions`.

        Returns:
            Pair `(declared_bindings, excluded_bindings)` safe to send to Codalu.
        """
        hashes = self._view_file_hashes if self._view_file_hashes else None
        return self.verdicts.bindings(
            file_hashes=hashes,
            include_excluded=self.apply_exclusions,
        )

    def _open_params(self) -> dict[str, Any]:
        """Build the JSON-RPC parameters for `open`.

        Returns:
            Parameters dictionary for `codalu`'s `open` method.
        """
        params: dict[str, Any] = {"root": str(self.root.resolve())}
        if self.analysis:
            params["analysis"] = list(self.analysis)
        if self.judgement:
            params["judgement"] = list(self.judgement)
        source_roots = self._effective_source_roots()
        if source_roots:
            params["source_roots"] = source_roots
        if self.test_roots:
            params["test_roots"] = list(self.test_roots)
        if self.search_roots:
            params["search_roots"] = list(self.search_roots)
        excludes = self._effective_excludes()
        if excludes:
            params["exclude"] = excludes
        declared, excluded = self._current_bindings()
        if declared:
            params["declared_bindings"] = declared
        if excluded:
            params["excluded_bindings"] = excluded
        return params

    def _reset_state_sync(self) -> None:
        """Clear worker references and view caches after closing or losing the worker."""
        self._worker = None
        self._view = None
        self._pinned_views.clear()
        self._view_gaps = ()
        self._view_file_hashes.clear()
        self._impact_cache.clear()

    def _release_sync(self, worker: _Worker, view_id: str) -> None:
        """Release one acquired view handle in the worker, suppressing errors on a dead worker.

        Args:
            worker: Live `_Worker` instance.
            view_id: View handle ID to release once.
        """
        if worker.alive():
            with suppress(CodaluError):
                worker.call("release", {"view": view_id})

    def _pin_view_sync(self, worker: _Worker, view_id: str) -> None:
        """Record a caller-pinned handle and evict the oldest handle beyond `max_retained_views`.

        Args:
            worker: Live `_Worker` instance.
            view_id: View ID whose handle was retained for the caller.
        """
        self._pinned_views.append(view_id)
        cap = max(1, self.max_retained_views)
        while len(self._pinned_views) > cap:
            oldest = self._pinned_views.pop(0)
            self._release_sync(worker, oldest)

    def _ensure_worker_sync(self) -> _Worker:
        """Return a live `_Worker`, starting one if needed. Runs inside a worker thread.

        Returns:
            Running `_Worker` instance.

        Raises:
            CodaluError: Binary cannot be found, is refused as untrusted, or failed to start.
        """
        if self._worker is not None and self._worker.alive():
            return self._worker
        if self._worker is not None:
            self._worker.close()
            self._reset_state_sync()
        executable = self.binary or find_codalu_binary()
        if executable is None:
            raise CodaluError("codalu binary not found")
        launcher = self.launcher or confined
        self._worker = _Worker(
            executable,
            self.root,
            self.request_timeout_s,
            launcher,
            allow_unsandboxed_workspace_binary=self.allow_unsandboxed_workspace_binary,
        )
        return self._worker

    def _open_or_refresh_sync(
        self,
        files: Mapping[str, str | None] | None = None,
        *,
        pin: bool = False,
    ) -> str:
        """Open or refresh the current Codalu view synchronously with handle cleanup.

        Every `open`/`view` RPC increments the worker's handle refcount for the returned
        view ID. This method ensures internal refreshes (`pin=False`) keep exactly one live
        handle (`self._view`) and release superseded or duplicate handles immediately.
        Explicit caller operations (`open`, `refresh`, `apply_verdicts`) pass `pin=True` so
        returned handles remain live for `diff_views` until `release()` or FIFO eviction.

        Args:
            files: Optional overlay mapping of checkout-relative path to text (or None to delete).
                Omit to refresh from disk.
            pin: Retain one handle for the returned view ID in `self._pinned_views`.

        Returns:
            Active Codalu view ID.

        Raises:
            CodaluError: Worker failed to open or refresh the view.
        """
        worker = self._ensure_worker_sync()
        declared, excluded = self._current_bindings()
        if self._view is None:
            reply = worker.call("open", self._open_params())
            self._view = str(reply["view"])
            self._view_gaps = tuple(reply.get("coverage_gaps", ()))
            if files is None:
                if pin:
                    # Acquire an extra handle only if we need both _view and a pinned handle;
                    # here we instead acquire on next view change by keeping _view alive and
                    # tracking whether _view is shared with _pinned_views via handle counting:
                    # keep one dedicated handle per pinned entry by requesting a lightweight
                    # identical view when needed, or simpler: _view holds 1 handle, and each
                    # entry in _pinned_views holds 1 handle.
                    extra = worker.call("view", {"base": self._view, "files": {}})
                    self._pin_view_sync(worker, str(extra["view"]))
                return self._view
        prev_view = self._view
        params: dict[str, Any] = {
            "base": prev_view,
            "declared_bindings": declared,
            "excluded_bindings": excluded,
        }
        if files is not None:
            params["files"] = dict(files)
        try:
            reply = worker.call("view", params)
        except CodaluError:
            # Restart once on a dead worker, then reopen cleanly.
            if worker.alive():
                raise
            worker.close()
            self._reset_state_sync()
            worker = self._ensure_worker_sync()
            reply = worker.call("open", self._open_params())
            prev_view = None
            opened_view = str(reply["view"])
            self._view = opened_view
            self._view_gaps = tuple(reply.get("coverage_gaps", ()))
            if files is not None:
                reply = worker.call(
                    "view",
                    {
                        "base": opened_view,
                        "files": dict(files),
                        "declared_bindings": declared,
                        "excluded_bindings": excluded,
                    },
                )
                prev_view = opened_view
        new_view = str(reply["view"])
        if prev_view is None:
            # Fresh open (no extra view call happened).
            self._view = new_view
            self._view_gaps = tuple(reply.get("coverage_gaps", ()))
            if pin:
                extra = worker.call("view", {"base": new_view, "files": {}})
                self._pin_view_sync(worker, str(extra["view"]))
            return new_view
        # `worker.call("view", ...)` acquired one new handle for `new_view` while
        # `self._view` still owns one handle for `prev_view`.
        if new_view == prev_view:
            if pin:
                # Transfer the newly acquired duplicate handle into `_pinned_views`.
                self._pin_view_sync(worker, new_view)
            else:
                # Drop the duplicate handle so refcount stays at 1 for `self._view`.
                self._release_sync(worker, new_view)
        else:
            # Replace `self._view` and release the old internal handle.
            self._release_sync(worker, prev_view)
            self._view = new_view
            self._impact_cache.clear()
            self._view_file_hashes.clear()
            if pin:
                extra = worker.call("view", {"base": new_view, "files": {}})
                self._pin_view_sync(worker, str(extra["view"]))
        self._view_gaps = tuple(reply.get("coverage_gaps", ()))
        return new_view

    def _resolve_target_sync(self, worker: _Worker, view: str, unit: Unit) -> str | None:
        """Map Calu's `Unit(path, qualname, line)` to Codalu's exact qualified target ID.

        Uses the 1-based `line` emitted by Codalu's `outline` (falling back to byte offset
        conversion for older binaries) so overloaded, getter/setter, or conditional `#N`
        units resolve accurately by line number.

        Args:
            worker: Live `_Worker` instance.
            view: Active Codalu view ID.
            unit: Calu unit describing path, file-local qualname and optional 1-based line.

        Returns:
            Exact Codalu unit ID, or None if the file or definition isn't indexed.
        """
        rel_path = unit.path.replace("\\", "/")
        try:
            outline = worker.call("outline", {"view": view, "path": rel_path})
        except CodaluError:
            return None
        content_hash = outline.get("content_hash")
        if isinstance(content_hash, str) and content_hash:
            self._view_file_hashes[rel_path] = content_hash
        module = str(outline.get("module", ""))
        if not module:
            return None
        if not unit.qualname:
            return module
        units: list[dict[str, Any]] = list(outline.get("units", ()))
        candidates = [
            u
            for u in units
            if u.get("name") == unit.qualname
            or str(u.get("name", "")).startswith(f"{unit.qualname}#")
        ]
        if not candidates:
            return None
        if len(candidates) == 1 or unit.line <= 0:
            chosen = candidates[0]
        else:

            def _unit_line(row: Mapping[str, Any]) -> int:
                """Extract a 1-based line number from an outline unit entry.

                Args:
                    row: One outline unit dictionary from Codalu.

                Returns:
                    1-based start line number, or 0 if unavailable.
                """
                line = row.get("line")
                if isinstance(line, int) and line > 0:
                    return line
                return _offset_to_line(self.root, rel_path, int(row.get("start", 0)))

            chosen = min(candidates, key=lambda u: abs(_unit_line(u) - unit.line))
        return f"{module}.{chosen['name']}"

    def _impact_sync(
        self,
        unit: Unit,
        *,
        old_view: str | None = None,
        selectors: bool = False,
        refresh: bool = True,
    ) -> CodaluImpact:
        """Query Codalu for `unit` synchronously and convert sites into `CodaluImpact`.

        Args:
            unit: Unit whose callers and obligations to inspect.
            old_view: Optional comparison view ID for two-version queries.
            selectors: Whether to include selector sites even for documented declarations.
            refresh: Refresh the view from disk before querying.

        Returns:
            Structured `CodaluImpact` (degrades gracefully on error).
        """
        try:
            view = (
                self._open_or_refresh_sync(pin=False)
                if refresh
                else (self._view or self._open_or_refresh_sync(pin=False))
            )
            worker = self._ensure_worker_sync()
            target = self._resolve_target_sync(worker, view, unit)
            if target is None:
                return CodaluImpact(
                    view=view,
                    target="",
                    coverage_gaps=self._view_gaps,
                    complete=False,
                    problem=f"unit not indexed by codalu: {unit.path}:{unit.qualname}",
                )
            params: dict[str, Any] = {"view": view, "targets": [target]}
            if old_view is not None:
                params["old"] = old_view
            if selectors:
                params["selectors"] = True
            reply = worker.call("impact", params)
        except CodaluError as exc:
            return CodaluImpact(view=self._view or "", target="", complete=False, problem=str(exc))

        gaps = tuple(reply.get("coverage_gaps", ()))
        blocking_gaps = tuple(g for g in gaps if _is_blocking_gap(g))
        line_cache: dict[str, list[str]] = {}
        confirmed: dict[tuple[str, int], Place] = {}
        unclear: dict[tuple[str, int], Place] = {}
        ruled_out: dict[tuple[str, int], Place] = {}
        covered: dict[tuple[str, int], Place] = {}
        confirmed_spans: list[_SiteSpan] = []
        unclear_spans: list[_SiteSpan] = []
        ruled_out_spans: list[_SiteSpan] = []
        decorated: list[str] = []

        unit_rel = unit.path.replace("\\", "/")
        for site in reply.get("sites", ()):
            path = str(site.get("path", "")).replace("\\", "/")
            line = int(site.get("line", 0))
            col = int(site.get("column", 0))
            end_line = int(site.get("end_line", line))
            end_col = int(site.get("end_column", col))
            if not path or line <= 0:
                continue
            site_hash = site.get("content_hash")
            if isinstance(site_hash, str) and site_hash:
                self._view_file_hashes[path] = site_hash
            if path == unit_rel and unit.line > 0 and line == unit.line:
                continue
            on_def = site.get("on_definition")
            if isinstance(on_def, str) and on_def and on_def not in decorated:
                decorated.append(on_def)
            place = Place(
                path=path,
                line=line,
                column=col,
                text=_read_line(self.root, path, line, line_cache),
            )
            span = _SiteSpan(
                path=path,
                line=line,
                column=col,
                end_line=max(line, end_line),
                end_column=end_col,
            )
            key = (path, line)
            answer = site.get("answer")
            if answer == "reaches":
                confirmed.setdefault(key, place)
                confirmed_spans.append(span)
            elif answer == "covered":
                covered.setdefault(key, place)
                confirmed.setdefault(key, place)
                confirmed_spans.append(span)
            elif answer == "unknown":
                unclear.setdefault(key, place)
                unclear_spans.append(span)
            elif answer == "ruled_out":
                ruled_out.setdefault(key, place)
                ruled_out_spans.append(span)

        for key in confirmed:
            unclear.pop(key, None)
            ruled_out.pop(key, None)
        for key in unclear:
            ruled_out.pop(key, None)

        matches = tuple(_parse_protocol_match(row) for row in reply.get("protocol_matches", ()))
        problem = _format_gaps(blocking_gaps)
        result = CodaluImpact(
            view=view,
            target=target,
            referrers=tuple(confirmed[k] for k in sorted(confirmed)),
            unclear=tuple(unclear[k] for k in sorted(unclear)),
            ruled_out=tuple(ruled_out[k] for k in sorted(ruled_out)),
            covered=tuple(covered[k] for k in sorted(covered)),
            decorated_units=tuple(decorated),
            obligations=tuple(reply.get("obligations", ())),
            protocol_matches=matches,
            coverage_gaps=gaps,
            complete=not blocking_gaps,
            problem=problem,
            _referrer_spans=tuple(confirmed_spans),
            _unclear_spans=tuple(unclear_spans),
            _ruled_out_spans=tuple(ruled_out_spans),
        )
        if old_view is None and not selectors:
            self._impact_cache[view, unit] = result
        return result

    async def open(self) -> str:
        """Open the checkout in `codalu` and pin a handle to the returned view ID.

        Returns:
            Active Codalu view ID.

        Raises:
            CodaluError: Starting `codalu` or opening the checkout failed.
        """
        async with self._lock:
            return await anyio.to_thread.run_sync(
                lambda: self._open_or_refresh_sync(None, pin=True)
            )

    async def refresh(self, files: Mapping[str, str | None] | None = None) -> str:
        """Refresh the active view from disk or apply an in-memory overlay, pinning a handle.

        Args:
            files: Optional mapping of checkout-relative paths to source text (or None to delete).
                Omit to scan disk changes incrementally.

        Returns:
            Updated Codalu view ID.

        Raises:
            CodaluError: Worker refresh failed.
        """
        async with self._lock:
            return await anyio.to_thread.run_sync(
                lambda: self._open_or_refresh_sync(files, pin=True)
            )

    async def release(self, view: str) -> None:
        """Release one pinned handle obtained from `open`, `refresh`, or `apply_verdicts`.

        Args:
            view: View ID to release.
        """

        def _run() -> None:
            """Release one matching pinned handle synchronously."""
            if view in self._pinned_views:
                self._pinned_views.remove(view)
                if self._worker is not None:
                    self._release_sync(self._worker, view)

        async with self._lock:
            await anyio.to_thread.run_sync(_run)

    async def apply_verdicts(self) -> str:
        """Push cached `self.verdicts` (`declared_bindings`/`excluded_bindings`) to the worker.

        Returns:
            Updated Codalu view ID reflecting the latest oracle verdicts (pinned for caller).

        Raises:
            CodaluError: Worker update failed.
        """
        async with self._lock:
            return await anyio.to_thread.run_sync(lambda: self._open_or_refresh_sync({}, pin=True))

    async def impact_details(
        self,
        unit: Unit,
        *,
        old_view: str | None = None,
        selectors: bool = False,
        refresh: bool = True,
    ) -> CodaluImpact:
        """Run a full Codalu `impact` query for `unit`.

        Args:
            unit: Unit to query.
            old_view: Optional previous view ID for two-version impact.
            selectors: Include concrete selector sites even for documented declarations.
            refresh: Refresh from disk before querying (True by default).

        Returns:
            `CodaluImpact` with sites, obligations, `decorated_units`, and `protocol_matches`.
        """
        async with self._lock:
            return await anyio.to_thread.run_sync(
                lambda: self._impact_sync(
                    unit, old_view=old_view, selectors=selectors, refresh=refresh
                )
            )

    async def diff_views(self, old_view: str, new_view: str) -> CodaluChanges:
        """Compare two immutable views via Codalu's `changes` request.

        Args:
            old_view: Earlier view ID.
            new_view: Newer view ID.

        Returns:
            `CodaluChanges` with changed units, bindings, obligations, and protocol diffs.

        Raises:
            CodaluError: Worker rejected the views or failed.
        """

        def _run() -> CodaluChanges:
            """Execute the synchronous `changes` RPC inside a worker thread.

            Returns:
                Parsed `CodaluChanges` record.
            """
            worker = self._ensure_worker_sync()
            reply = worker.call("changes", {"old": old_view, "new": new_view})
            return CodaluChanges(
                old_view=old_view,
                new_view=new_view,
                changed_units=tuple(reply.get("units", ())),
                bindings=tuple(reply.get("bindings", ())),
                added_obligations=tuple(reply.get("added_obligations", ())),
                removed_obligations=tuple(reply.get("removed_obligations", ())),
                protocol_matches=tuple(
                    _parse_protocol_match(row) for row in reply.get("protocol_matches", ())
                ),
                protocol_unmatches=tuple(
                    _parse_protocol_unmatch(row) for row in reply.get("protocol_unmatches", ())
                ),
            )

        async with self._lock:
            return await anyio.to_thread.run_sync(_run)

    async def referrers(self, unit: Unit) -> Referrers:
        """Find places referencing `unit`, implementing `ReferenceIndex`.

        Never raises on missing binaries, timeouts, or parse failures: degrades to
        `complete=False` with `problem` describing the cause.

        Args:
            unit: Unit whose references to find.

        Returns:
            `Referrers` with confirmed, unclear, and dismissed counts.
        """
        impact = await self.impact_details(unit, refresh=True)
        return Referrers(
            referrers=impact.referrers,
            unclear=impact.unclear,
            dismissed=len(impact.ruled_out),
            complete=impact.complete,
            problem=impact.problem,
        )

    async def resolve(self, place: Place, unit: Unit) -> Resolution:
        """Resolve one candidate word-search occurrence against `unit`, implementing `Resolver`.

        Matches `place` against exact site line and column spans so a `ruled_out` site on
        one expression never dismisses another occurrence on the same line. Uses the cached
        `CodaluImpact` from the current view when available so `CombinedIndex` pays zero
        extra IPC round-trips per candidate place. Never raises.

        Args:
            place: Candidate occurrence of `unit.name`.
            unit: Unit being checked.

        Returns:
            `Resolution.UNIT` for confirmed/covered spans, `Resolution.OTHER` for ruled-out
            spans when the view has no blocking gaps, otherwise `Resolution.UNKNOWN`.
        """
        async with self._lock:
            cached = self._impact_cache.get((self._view, unit)) if self._view is not None else None
            if cached is None:
                cached = await anyio.to_thread.run_sync(
                    lambda: self._impact_sync(unit, refresh=False)
                )
        if any(span.contains(place) for span in cached._referrer_spans):
            return Resolution.UNIT
        if any(span.contains(place) for span in cached._unclear_spans):
            return Resolution.UNKNOWN
        if cached.complete and any(span.contains(place) for span in cached._ruled_out_spans):
            return Resolution.OTHER
        return Resolution.UNKNOWN

    async def close(self) -> None:
        """Release all retained view handles, stop `codalu serve`, and clear cached state."""

        def _close() -> None:
            """Release live handles and close the child worker synchronously."""
            if self._worker is not None:
                if self._view is not None:
                    self._release_sync(self._worker, self._view)
                for pinned in list(self._pinned_views):
                    self._release_sync(self._worker, pinned)
                self._worker.close()
            self._reset_state_sync()

        async with self._lock:
            await anyio.to_thread.run_sync(_close)


async def compare_indexes(
    baseline: ReferenceIndex,
    codalu: CodaluIndex,
    unit: Unit,
) -> ShadowComparison:
    """Compare Calu's baseline index and `CodaluIndex` side by side in shadow (`track`) mode.

    Runs both queries independently and separates `only_in_baseline` places into those
    Codalu explicitly ruled out (`baseline_only_ruled_out`) versus those Codalu emitted no
    site for (`baseline_only_omitted`), without affecting enforcement.

    Args:
        baseline: Calu's active reference index (for example `CombinedIndex` or `SearchIndex`).
        codalu: `CodaluIndex` pointed at the same checkout.
        unit: Changed unit to compare.

    Returns:
        `ShadowComparison` summarizing differences, site breakdowns, and timings.
    """
    t0 = time.perf_counter()
    base = await baseline.referrers(unit)
    baseline_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    impact = await codalu.impact_details(unit, refresh=True)
    codalu_ms = (time.perf_counter() - t1) * 1000.0

    base_set = frozenset((p.path, p.line) for p in (*base.referrers, *base.unclear))
    codalu_set = frozenset((p.path, p.line) for p in (*impact.referrers, *impact.unclear))
    ruled_out_set = frozenset((p.path, p.line) for p in impact.ruled_out)
    unknown_set = frozenset((p.path, p.line) for p in impact.unclear)
    covered_set = frozenset((p.path, p.line) for p in impact.covered)
    only_baseline = sorted(base_set - codalu_set)
    return ShadowComparison(
        unit=unit,
        baseline_places=base_set,
        codalu_places=codalu_set,
        only_in_baseline=tuple(only_baseline),
        only_in_codalu=tuple(sorted(codalu_set - base_set)),
        baseline_ms=baseline_ms,
        codalu_ms=codalu_ms,
        codalu_complete=impact.complete,
        codalu_problem=impact.problem,
        pending_protocols=impact.protocol_matches,
        codalu_ruled_out=ruled_out_set,
        codalu_unknown=unknown_set,
        codalu_covered=covered_set,
        baseline_only_ruled_out=tuple(p for p in only_baseline if p in ruled_out_set),
        baseline_only_omitted=tuple(p for p in only_baseline if p not in ruled_out_set),
    )
