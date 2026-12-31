"""Zero-dependency Python client and trace validator for a local ``codalu`` worker.

Codalu indexes source trees into immutable snapshots called *views* so a code
reviewer can compare callers and contracts before and after an edit. ``Worker``
manages one ``codalu serve`` subprocess over newline-delimited JSON-RPC 2.0:

- A view handle belongs to the worker process that issued it. Keep the previous
  view open until you finish comparing it with the edit, and release each
  acquired handle once.
- If the worker dies or times out, discard its handles, start a new ``Worker``,
  reopen the checkout, and reconstruct any earlier contents via overlays. Never
  treat a worker failure as "zero callers found" (see ``Worker.call_or_gap``).
- The worker reads configured source and dependency trees and writes nothing into
  them. With ``type_oracles`` in a request it also starts the named type checkers.
  It and they can then write files to the user's cache and temporary directories.

This module also provides ``conflict_unit`` (attributing a broken protocol or
inheritance obligation to a single changed unit) and an optional trace-checking
workflow (``observations``, ``compare_observations``, ``missing_edges``) that
profiles Python calls in the calling thread via ``sys.setprofile`` and checks
whether static ``impact`` queries account for them. While filtering Python 3.14+
synthetic ``__annotate__`` frames, ``observations`` reads and parses visited
source files with ``ast.parse``. Importing this module starts no process or
profiler.
"""

import ast
import json
import os
import subprocess
import sys
from collections import defaultdict
from contextlib import contextmanager, suppress
from functools import lru_cache
from inspect import CO_NEWLOCALS
from pathlib import Path
from threading import Timer


class Worker:
    """Own one synchronous JSON-RPC session and its live views.

    Use a context manager to close the pipes and reap the child. Send one
    request at a time. The worker inherits this process's environment, current
    directory and stderr. Use a trusted executable and pass only directories
    it should read. The client doesn't retry a failed command.
    """

    def __init__(self, executable="codalu", request_seconds=60):
        """Start the worker in serve mode with private stdin and stdout pipes.

        Args:
            executable: Executable path or command resolved on PATH. Defaults to codalu.
            request_seconds: Wall-clock limit per request in seconds, 60 by default.
                A timeout kills the worker and invalidates all its views.

        Raises:
            OSError: The executable couldn't be started.
        """
        self.request_seconds = request_seconds
        self.child = subprocess.Popen(
            [executable, "serve"],
            text=True,
            encoding="utf-8",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.sequence = 0

    def __enter__(self):
        """Use the process started at construction without acquiring a new view.

        Returns:
            This worker, ready for one request at a time.
        """
        return self

    def __exit__(self, *exc):
        """Close the pipes, wait up to five seconds, then kill and reap a stalled worker.

        Does not suppress exceptions from the context body, though a cleanup
        failure (TimeoutExpired or OSError) will replace any body exception.

        Args:
            exc: Exception type, exception and traceback from the context manager.

        Raises:
            subprocess.TimeoutExpired: The worker needed forceful shutdown.
            OSError: Closing a pipe or stopping the worker failed.
        """
        try:
            # The child may have already exited (for example after a timeout kill).
            with suppress(BrokenPipeError):
                self.child.stdin.close()
            self.child.wait(timeout=5)
        finally:
            if self.child.poll() is None:
                self.child.kill()
                self.child.wait()
            self.child.stdout.close()

    def call(self, method, **params):
        """Send one request and wait for its matching reply.

        The method determines what the worker reads and which handles it holds.
        Opening or deriving a view acquires a handle even if the ID is unchanged.
        Release each acquisition once. A timeout kills the process and invalidates
        every handle. Don't issue concurrent requests on the same worker.

        Args:
            method: Worker method name, such as open, view, impact or release.
            params: JSON-compatible keyword arguments for that method.

        Returns:
            The method's result object. Check coverage_gaps before relying on a query.

        Raises:
            RuntimeError: The worker stopped, timed out or sent a mismatched reply.
            ValueError: The request was rejected or the response wasn't valid JSON.
            TypeError: An argument couldn't be encoded as JSON.
            OSError: The worker's pipes failed.
        """
        # Killing the child closes its stdout, unblocking readline() as EOF.
        timer = Timer(self.request_seconds, self.child.kill)
        timer.start()
        try:
            return self._exchange(method, params)
        finally:
            timer.cancel()
            timer.join()

    def call_or_gap(self, method, **params):
        """Send one worker request, turning transport or worker failures into a coverage gap.

        Sends a synchronous JSON-RPC request subject to request_seconds (killing
        the worker on timeout) and acquires or releases handles according to
        method. Catches OSError, RuntimeError and ValueError so a dead worker or
        rejected request is never mistaken for an empty list of callers. If the
        worker died, start a new one and reopen the checkout before using any
        further handles.

        Args:
            method: Worker method name.
            params: JSON-compatible keyword arguments for that method.

        Returns:
            The normal result, or a dict with only coverage_gaps (one gap with
            scope worker and path None, since it is about no file) on a failed
            exchange. A failure never yields an empty list of sites.

        Raises:
            TypeError: A parameter couldn't be encoded as JSON.
        """
        try:
            return self.call(method, **params)
        except (OSError, RuntimeError, ValueError) as error:
            gap = {"path": None, "cause": str(error), "method": method, "scope": "worker"}
            return {"coverage_gaps": [gap]}

    def _exchange(self, method, params):
        """Advance the sequence number and exchange one line with the child.

        The caller owns timeout enforcement and exclusive use of both pipes.

        Args:
            method: JSON-RPC method name.
            params: Dictionary of JSON-compatible parameters.

        Returns:
            The result object for this exact sequence number.

        Raises:
            OSError: A pipe operation failed.
            RuntimeError: No matching JSON-RPC result arrived.
            TypeError: A parameter couldn't be encoded as JSON.
            ValueError: The worker rejected the request or returned invalid JSON.
        """
        self.sequence += 1
        payload = dict(jsonrpc="2.0", id=self.sequence, method=method, params=params)
        self.child.stdin.write(json.dumps(payload) + "\n")
        self.child.stdin.flush()
        line = self.child.stdout.readline()
        if not line:
            raise RuntimeError("codalu stopped without replying")
        reply = json.loads(line)
        if (
            not isinstance(reply, dict)
            or reply.get("id") != self.sequence
            or reply.get("jsonrpc") != "2.0"
        ):
            raise RuntimeError("unexpected response from codalu")
        if "error" in reply:
            raise ValueError(reply["error"])
        if not isinstance(reply.get("result"), dict):
            raise RuntimeError("missing result object from codalu")
        return reply["result"]


def conflict_unit(changes, obligation):
    """Identify the single changed unit responsible for a broken obligation.

    When a reviewer confirms that an implementation and its declared contract
    disagree, they want to report one finding on the edit that broke it rather
    than flagging every call site. Editing either endpoint (the implementation
    or the declaration) can break an existing obligation; if this edit *newly*
    established the obligation, the class that added inheritance, the hand-over
    site, or the callee whose parameter type was tightened can also be to blame.
    Adding another use of an already-bound obligation never shifts attribution.

    Pass the ``changes`` diff for the edit under review, even if unrelated edits
    landed later.

    Args:
        changes: The worker's ``changes`` reply for the edit under review.
        obligation: One current ``impact`` obligation, or a row of
            ``changes["added_obligations"]``.

    Returns:
        A single changed unit ID when the diff narrows attribution to exactly
        one candidate. Returns None when zero or multiple candidates changed
        together (two snapshots cannot establish edit order within a batch;
        keep one finding on the agreement and inspect edit history).

    Raises:
        ValueError: The obligation belongs to a different view than ``changes``.
    """
    # Rows from added_obligations omit "view" because they belong to changes["view"].
    if obligation.get("view", changes["view"]) != changes["view"]:
        raise ValueError("obligation belongs to a different view")
    endpoints = ("implementation", "declaration")
    candidates = {obligation[key] for key in endpoints}
    # Only blame witness sites when this edit newly established the obligation;
    # adding an extra use of an already-bound agreement must not move a finding.
    if any(
        all(added[key] == obligation[key] for key in endpoints)
        for added in changes["added_obligations"]
    ):
        for witness in obligation["witnesses"]:
            if witness["kind"] == "inheritance":
                candidates.add(witness["class"])
            elif witness["kind"] == "hand_over":
                location = witness["location"]
                # Prefer on_definition for decorators/defaults evaluated at import time.
                candidates.add(location.get("on_definition", location["owner"]))
                # Include the callee in case its parameter type was tightened to the protocol.
                if "callee" in location:
                    candidates.add(location["callee"])
    candidates.intersection_update(unit["id"] for unit in changes["units"])
    # Return a single unit only when attribution is unambiguous; if zero or multiple
    # candidate units changed together, two snapshots cannot determine edit order.
    return candidates.pop() if len(candidates) == 1 else None


@contextmanager
def observations(root, view, source_roots=()):
    """Record Python call edges in this thread for recall checks against a view.

    Use this context manager around a test run to collect the actual caller ->
    callee edges executed in the calling thread, then pass the resulting list
    to ``compare_observations`` or ``missing_edges`` to verify that Codalu's
    static ``impact`` index accounts for them.

    Installs a ``sys.setprofile`` callback on the calling thread and clears it
    to ``None`` on exit. External frames are skipped when finding the nearest
    project caller. Calls made while loading a module (decorators, defaults,
    class-body expressions) are attributed to the enclosing module or function,
    and lambdas/comprehensions inside a function or class are attributed to their
    lexical owner while preserving the call line inside the expression. Frames of
    module-level ones are skipped like external frames, so their calls are recorded
    at the nearest project caller further up the stack. When encountering frames
    named ``__annotate__``, this helper reads and parses the source file with
    ``ast.parse`` to distinguish Python 3.14+ (PEP 649) compiler-generated
    frames from user-written ``def __annotate__`` definitions. No runtime
    arguments or locals are captured. Callers execute their own tests and must
    ensure the loaded code matches ``view``.

    Args:
        root: Checkout directory used to identify project frames.
        view: Worker view ID for the code under test, copied onto each record.
        source_roots: Relative import roots under ``root``; matched longest
            prefix first. When empty, module names are relative to ``root``.

    Yields:
        A live list of distinct observation dicts with ``view``, ``owner``,
        ``target``, and 1-based ``line``. On CPython, when instruction ranges
        are available, records also include ``end_line`` and 0-based UTF-8 byte
        columns (``column`` to ``end_column``, exclusive).

    Raises:
        RuntimeError: Another profiler is already active on this thread.
    """
    root = Path(root).resolve()
    prefixes = sorted(map(Path, source_roots), key=lambda p: len(p.parts), reverse=True)
    if sys.getprofile() is not None:
        raise RuntimeError("another profiler is active")
    rows, seen = [], set()

    @lru_cache(maxsize=8192)
    def module_name(filename):
        """Find a Python module in the checkout without importing it.

        Cache path resolution once per spelling during the trace.

        Args:
            filename: Filename stored on a code object.

        Returns:
            Dotted import name, or None for relative and external paths.
        """
        if not os.path.isabs(filename):
            return None
        try:
            path = Path(filename).resolve().relative_to(root)
        except ValueError:
            return None
        for prefix in prefixes:
            if path.is_relative_to(prefix):
                path = path.relative_to(prefix)
                break
        return ".".join(path.with_suffix("").parts).removesuffix(".__init__")

    @lru_cache(maxsize=2048)
    def defined_annotate_lines(filename):
        """Return source line numbers of user-defined ``__annotate__`` functions.

        PEP 649 (Python 3.14+) synthesizes ``__annotate__`` code objects for
        annotated modules, classes and functions. Parsing the file once lets
        the tracer distinguish those compiler-generated frames from an explicit
        ``def __annotate__`` written in source.

        Args:
            filename: Absolute source path from a code object.

        Returns:
            Frozenset of 1-based line numbers where ``def __annotate__`` is defined.
        """
        try:
            tree = ast.parse(Path(filename).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            return frozenset()
        return frozenset(
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "__annotate__"
        )

    @lru_cache(maxsize=8192)
    def symbol_at(code, filename, qualname, caller):
        """Map a frame to the unit that the Python adapter can name.

        ``filename`` and ``qualname`` are part of the cache key because code
        objects compare equal without them: two files can hold the same function.

        Args:
            code: Python code object entering a call or on the calling stack.
            filename: The source path stored on ``code``.
            qualname: The qualified name stored on ``code``.
            caller: Include module code and give anonymous expressions inside a
                function or class their lexical owner, even when that function
                has already returned.

        Returns:
            Qualified project ID, or None for external and unnamed frames.
        """
        # Functions, lambdas and comprehensions set CO_NEWLOCALS; modules and class
        # bodies do not. Returning None for class bodies lets the caller walk up to
        # the enclosing module or function, matching Codalu's load-time attribution.
        if not code.co_flags & CO_NEWLOCALS:
            if caller and code.co_name == "<module>":
                return module_name(filename)
            return None
        module = module_name(filename)
        if not module:
            return None
        if code.co_name == "__annotate__" and code.co_firstlineno not in defined_annotate_lines(
            filename
        ):
            # PEP 649 synthesizes __annotate__ frames that have no source declaration.
            return None
        name = qualname.replace(".<locals>.", ".")
        if code.co_name.startswith("<"):
            # Attribute anonymous frames (<lambda>, comprehensions) to their lexical
            # owner when walking callers; skip them as targets or when module-scoped.
            if not caller or ".<" not in name:
                return None
            name = name.partition(".<")[0]
        return module + "." + name

    def symbol(code, caller=False):
        """Look up the unit of a code object with ``symbol_at``.

        Args:
            code: Python code object entering a call or on the calling stack.
            caller: Whether the frame is the calling one, as in ``symbol_at``.

        Returns:
            Qualified project ID, or None for external and unnamed frames.
        """
        return symbol_at(code, code.co_filename, code.co_qualname, caller)

    @lru_cache(maxsize=2048)
    def positions(code):
        """Decode the source ranges once per profiled CPython code object.

        Args:
            code: Caller code object, including inline cache instructions.

        Returns:
            A tuple of (line, last line, start column, end column) records
            indexed by two-byte code unit. Missing positions contain None.
        """
        return tuple(code.co_positions())

    def profile(frame, event, arg):
        """Record a distinct call from the nearest identifiable project frame.

        Append to this trace only on a Python call event with both endpoints
        inside the project. Count repeated calls at the same position once.

        Args:
            frame: Python frame entering or leaving a function.
            event: Event type from sys.setprofile.
            arg: Profiler payload. Ignored to avoid collecting runtime values.
        """
        if event != "call" or not (target := symbol(frame.f_code)):
            return
        caller = frame.f_back
        while caller and not (owner := symbol(caller.f_code, caller=True)):
            caller = caller.f_back
        if caller:
            line, last, column, end = caller.f_lineno, None, None, None
            if sys.implementation.name == "cpython" and caller.f_lasti >= 0:
                # CPython bytecode uses fixed 2-byte wordcode units, so f_lasti // 2
                # indexes the matching PEP 657 entry in code.co_positions().
                ranges = positions(caller.f_code)
                index = caller.f_lasti // 2
                if index < len(ranges) and None not in ranges[index]:
                    line, last, column, end = ranges[index]
            edge = (owner, target, line, last, column, end)
            if edge not in seen:
                seen.add(edge)
                row = dict(view=view, owner=owner, target=target, line=line)
                if column is not None:
                    row.update(column=column, end_line=last, end_column=end)
                rows.append(row)

    sys.setprofile(profile)
    try:
        yield rows
    finally:
        sys.setprofile(None)


def _trace_answer(row, sites, declarations):
    """Check that the executed use would lead to review or a binding check.

    Args:
        row: One runtime call with a line and optional expression range.
        sites: Candidate uses for this caller and target in the traced view.
        declarations: Contracts with witnesses for this target in that view.

    Returns:
        A matching static answer or None. An exclusion at the observed
        position is a failure even when another candidate overlaps it.
        Without a column the same rule applies to the whole line.
    """
    line = row["line"]
    last = row.get("end_line", line)
    candidates = [s for s in sites if s["line"] <= last and line <= s["end_line"]]
    if "column" in row and any("column" in s for s in candidates):
        start = (line, row["column"])
        exact = [s for s in candidates if (s["line"], s.get("column")) == start]
        if "end_column" in row:
            stop = (last, row["end_column"])
            # A coroutine begins running at "await f()", so the profiler
            # includes "await " while the indexed call begins at f.
            same_end = [
                s
                for s in candidates
                if (s["end_line"], s.get("end_column")) == stop
                and (s["line"], s["column"]) >= start
            ]
            # C functions like max() can call a Python key function, and
            # comprehensions/async-for loops wrap inner calls. Match nested sites.
            callbacks = [
                s
                for s in candidates
                if s["kind"] in {"call", "import", "reference", "select", "implicit"}
                and start <= (s["line"], s["column"])
                and (s["end_line"], s["end_column"]) <= stop
            ]
            # Prefer exact full span, then same-end (await), same-start, then nested callbacks.
            exact = [s for s in exact if s in same_end] or same_end or exact or callbacks
        # The decorator's source range includes @, but its execution may
        # point just after @. Context managers can point to the with keyword.
        candidates = exact or [s for s in candidates if s["kind"] in {"implicit", "decorate"}]
    # Any exclusion at the observed location fails the check conservatively.
    if any(s["answer"] == "ruled_out" for s in candidates):
        return None
    answers = {
        s["answer"]
        for s in candidates
        if (s["answer"] == "covered" and s.get("declaration") in declarations)
        or (s["answer"] in {"unknown", "reaches"} and s.get("review") is True)
    }
    return next((a for a in ("reaches", "covered", "unknown") if a in answers), None)


def compare_observations(worker, view, rows, **params):
    """Compare recorded runtime calls against independent static ``impact`` answers.

    Queries the worker's ``impact`` endpoint per distinct target (and, on a
    miss, numbered ``#2``..``#5`` siblings for Python ``@property`` accessors
    or conditional definitions that share a ``co_qualname``). Runtime
    observations are never sent to the worker, keeping the recall check
    independent of the index.

    Callers should restrict ``rows`` to the indexed scope and check coverage
    gaps separately. An ordinary call requires a matching caller and position:
    ``unknown`` sites count only when ``review`` is True, and ``covered`` sites
    require a live witnessed obligation on their declaration. Language
    convention methods such as ``__len__`` deliberately omit per-site entries;
    they match as ``"convention"`` when a convention witness exists and a
    ``unit`` query confirms the caller exists in ``view``.

    Args:
        worker: Running worker that owns ``view``.
        view: ID of the snapshot under test.
        rows: Observations with ``view``, ``owner``, ``target``, ``line``, and
            optional column/end range fields.
        **params: Further parameters of the ``impact`` request for each target,
            such as ``type_oracles``. Requests for numbered siblings are sent
            without them.

    Yields:
        Pairs of ``(observation, match)`` grouped in sorted target order.
        ``match`` is ``"reaches"``, ``"covered"``, ``"unknown"``, or
        ``"convention"``. ``None`` means unexplained, including a stale view,
        missing target, or a ``ruled_out`` exclusion at the call position.

    Raises:
        RuntimeError: The worker stopped or timed out.
        OSError: Communication with the worker failed.
        TypeError: A view or target value couldn't be encoded as JSON.
    """
    by_target = defaultdict(list)
    for row in rows:
        by_target[row["target"]].append(row)
    known_owners = {}
    for target, calls in sorted(by_target.items()):
        try:
            result = worker.call("impact", view=view, targets=[target], **params)
        except ValueError:
            for row in calls:
                yield row, None
            continue
        obligations = [
            o for o in result["obligations"] if o["view"] == view and o["implementation"] == target
        ]
        declarations = {o["declaration"] for o in obligations if o["witnesses"]}
        convention = any(w["kind"] == "convention" for o in obligations for w in o["witnesses"])
        sites = defaultdict(list)
        for site in result["sites"]:
            # Configuration locations have structured owners. A Python
            # stack frame can only match a code unit.
            if site["view"] == view and site["target"] == target and isinstance(site["owner"], str):
                sites[site["owner"]].append(site)
        sibling_cache = {}
        for row in calls:
            if row["view"] != view:
                yield row, None
                continue
            owner = row["owner"]
            match = _trace_answer(row, sites.get(owner, ()), declarations)
            if match is None:
                # Python gives @property getters and setters (and conditional
                # branches) the same co_qualname; check numbered #2/#3 siblings.
                for suffix in range(2, 6):
                    alt = f"{target}#{suffix}"
                    if alt not in sibling_cache:
                        try:
                            alt_res = worker.call("impact", view=view, targets=[alt])
                        except ValueError:
                            sibling_cache[alt] = None
                        else:
                            alt_obs = [
                                o
                                for o in alt_res["obligations"]
                                if o["view"] == view and o["implementation"] == alt
                            ]
                            alt_decls = {o["declaration"] for o in alt_obs if o["witnesses"]}
                            alt_sites = defaultdict(list)
                            for site in alt_res["sites"]:
                                if (
                                    site["view"] == view
                                    and site["target"] == alt
                                    and isinstance(site["owner"], str)
                                ):
                                    alt_sites[site["owner"]].append(site)
                            sibling_cache[alt] = (alt_sites, alt_decls)
                    cached = sibling_cache[alt]
                    if cached is None:
                        break
                    match = _trace_answer(row, cached[0].get(owner, ()), cached[1])
                    if match is not None:
                        break
            if match is None and convention and not sites:
                # Confirm the caller is an indexed unit in this view before
                # crediting a convention obligation without per-site evidence.
                if owner not in known_owners:
                    try:
                        worker.call("unit", view=view, target=owner)
                    except ValueError:
                        known_owners[owner] = False
                    else:
                        known_owners[owner] = True
                if known_owners[owner]:
                    match = "convention"
            yield row, match


def missing_edges(worker, view, rows):
    """Find observed calls the static answers fail to account for.

    Queries the worker via compare_observations (impact, plus unit lookups for
    convention methods) without sending runtime observations.

    Args:
        worker: Running worker that owns the view.
        view: View ID the test ran against.
        rows: Iterable of observations from that test.

    Yields:
        Each original observation that compare_observations couldn't match.

    Raises:
        RuntimeError: The worker stopped or timed out.
        OSError: Communication with the worker failed.
        TypeError: A view or target value couldn't be encoded as JSON.
    """
    for row, match in compare_observations(worker, view, rows):
        if match is None:
            yield row
