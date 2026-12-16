"""Look up code through one local codalu process using only the standard library.

A view handle belongs to the worker that issued it. Keep the previous view
until you've compared it with the edit and release each handle once.
If the process dies, reopen the checkout and reconstruct any old contents
you need. An empty answer from a healthy worker is different from a failure.

The worker reads configured source and dependency trees. Only scan_package
writes a cache. The optional observations context profiles the calling thread
while your own test runs. Importing this module starts no process or profiler.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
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

        Any exception from the context body continues to the caller after cleanup.

        Args:
            exc: Exception type, exception and traceback from the context manager.

        Raises:
            subprocess.TimeoutExpired: The worker needed forceful shutdown.
            OSError: Closing a pipe or stopping the worker failed.
        """
        try:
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
        timer = Timer(self.request_seconds, self.child.kill)
        timer.start()
        try:
            return self._exchange(method, params)
        finally:
            timer.cancel()
            timer.join()

    def call_or_gap(self, method, **params):
        """Preserve a failed lookup as a coverage gap a review client can act on.

        This has the same effects as call. If the worker died, start a new one
        and reopen the checkout before using any further handles.

        Args:
            method: Worker method name.
            params: JSON-compatible keyword arguments for that method.

        Returns:
            The normal result, or just coverage_gaps with scope worker on a failed
            exchange. A failure never yields an empty list of sites.

        Raises:
            TypeError: A parameter couldn't be encoded as JSON.
        """
        try:
            return self.call(method, **params)
        except (OSError, RuntimeError, ValueError) as error:
            return {"coverage_gaps": [{"cause": str(error), "method": method, "scope": "worker"}]}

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

    def scan_package(self, directory, cache):
        """Find names a dependency may use on objects passed into it.

        Read regular Python, JavaScript and TypeScript source below the package,
        skipping symlinks and Git metadata. Hash paths and bytes on every call.
        On a cache miss, send UTF-8 source to the worker in batches and atomically
        replace the entry only after a complete scan. No package code runs.

        Args:
            directory: Root of a stable installed package or source tree.
            cache: Trusted directory for JSON entries, created on the first successful miss.

        Returns:
            Sorted distinct attribute spellings. A hit alone doesn't prove a callback.

        Raises:
            ValueError: No sources, invalid UTF-8, changed input or a worker gap.
            OSError: Directory traversal, cache access or worker communication failed.
            RuntimeError: The worker stopped or timed out.
        """
        directory, cache = Path(directory).resolve(), Path(cache)
        key = hashlib.sha256(b"codalu-attributes-v2")
        files = []
        for root, dirs, names in os.walk(directory, onerror=_raise_io):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(names):
                path = Path(root, name)
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.suffix
                    not in (
                        ".py",
                        ".pyi",
                        ".ts",
                        ".tsx",
                        ".js",
                        ".jsx",
                        ".mts",
                        ".cts",
                        ".cjs",
                        ".mjs",
                    )
                ):
                    continue
                rel = path.relative_to(directory).as_posix()
                digest = hashlib.sha256(path.read_bytes()).digest()
                files.append((rel, digest))
                key.update(rel.encode() + b"\0")
                key.update(digest)
        if not files:
            raise ValueError("package has no supported sources")
        dest = cache / (key.hexdigest() + ".json")
        try:
            data = json.loads(dest.read_text())
            if isinstance(data, list) and all(isinstance(x, str) for x in data):
                return data
        except (FileNotFoundError, ValueError):
            pass
        names = set()
        for start in range(0, len(files), 32):
            batch = {}
            for rel, digest in files[start : start + 32]:
                content = (directory / rel).read_bytes()
                if hashlib.sha256(content).digest() != digest:
                    raise ValueError(f"package changed during scan at {rel}")
                batch[rel] = content.decode("utf-8")
            result = self.call("scan", files=batch)
            if result["coverage_gaps"]:
                raise ValueError(result["coverage_gaps"])
            names.update(result["attributes"])
        data = sorted(names)
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=cache, delete=False) as tmp:
            json.dump(data, tmp)
        os.replace(tmp.name, dest)
        return data


def conflict_unit(changes, obligation):
    """Find one place to report a confirmed conflict after a single edit.

    The reviewer decides whether the agreement broke. Pass the change that
    introduced the conflict, even if an unrelated edit happened later.
    A changed implementation or declaration can break an existing agreement.
    The first use can also establish a requirement neither endpoint used to
    have. An extra use of an existing agreement doesn't move a finding there.

    Args:
        changes: The worker's changes reply for the edit under review.
        obligation: One current impact obligation, or a row of added_obligations.

    Returns:
        A single changed unit ID if the evidence identifies one candidate.
        None means keep one finding on the agreement and check the edit
        history. Two snapshots can't order changes within a batch.

    Raises:
        ValueError: The evidence belongs to a different view.
    """
    if obligation.get("view", changes["view"]) != changes["view"]:
        raise ValueError("obligation belongs to a different view")
    endpoints = ("implementation", "declaration")
    candidates = {obligation[key] for key in endpoints}
    if any(
        all(added[key] == obligation[key] for key in endpoints)
        for added in changes["added_obligations"]
    ):
        for witness in obligation["witnesses"]:
            if witness["kind"] == "inheritance":
                candidates.add(witness["class"])
            elif witness["kind"] == "hand_over":
                location = witness["location"]
                candidates.add(location.get("on_definition", location["owner"]))
                if "callee" in location:
                    candidates.add(location["callee"])
    candidates.intersection_update(unit["id"] for unit in changes["units"])
    return candidates.pop() if len(candidates) == 1 else None


def _raise_io(error):
    """Abort a package scan if a directory couldn't be inspected.

    A partial list must never become a reusable cache entry.

    Args:
        error: Filesystem failure supplied by os.walk.

    Raises:
        OSError: The original directory traversal error.
    """
    raise error


@contextmanager
def observations(root, view, source_roots=()):
    """Trace test calls in this thread for later comparison with one snapshot.

    Install a profile callback for the duration of the context. Ignore
    external frames when choosing the nearest project caller. Include calls
    made while loading a module, such as decorators and defaults. Attribute a
    lambda or comprehension to its enclosing definition, keeping the line
    inside the expression. Remove the callback on exit. No arguments or
    locals are saved. Callers run their own tests and must ensure they
    match the named view.

    Args:
        root: Checkout directory used to identify project frames.
        view: Worker ID for the contents under test, copied onto each observation.
        source_roots: Relative import roots, longest prefix first. With none,
            module names are relative to the checkout.

    Yields:
        A live list of distinct caller, target and one-based line records.
        When available, include the instruction's end_line and zero-based
        UTF-8 byte columns (column to end_column, exclusive).

    Raises:
        RuntimeError: Another profiler is active on this thread.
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

    @lru_cache(maxsize=8192)
    def symbol(code, caller=False):
        """Map a frame to the unit that the Python adapter can name.

        Args:
            code: Python code object entering a call or on the calling stack.
            caller: Include module code and give anonymous expressions their
                lexical owner even when that function has already returned.

        Returns:
            Qualified project ID, or None for external and unnamed frames.
        """
        if not caller and not code.co_flags & CO_NEWLOCALS:
            # Defining a class runs its body but doesn't call its constructor.
            return None
        if caller and code.co_name == "<module>":
            return module_name(code.co_filename)
        name = code.co_qualname.replace(".<locals>.", ".")
        if code.co_name.startswith("<"):
            if not caller or ".<" not in name:
                return None
            name = name.partition(".<")[0]
        module = module_name(code.co_filename)
        return module + "." + name if module else None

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
            # C functions like max() can call a Python key function. The
            # instruction spans max(..., key=f), the static reference just f.
            callbacks = [
                s
                for s in candidates
                if s["kind"] in {"reference", "select", "implicit"}
                and start <= (s["line"], s["column"])
                and (s["end_line"], s["end_column"]) <= stop
            ]
            exact = [s for s in exact if s in same_end] or same_end or exact or callbacks
        # The decorator's source range includes @, but its execution may
        # point just after @. Context managers can point to the with keyword.
        candidates = exact or [s for s in candidates if s["kind"] in {"implicit", "decorate"}]
    if any(s["answer"] == "ruled_out" for s in candidates):
        return None
    answers = {
        s["answer"]
        for s in candidates
        if (s["answer"] == "covered" and s.get("declaration") in declarations)
        or (s["answer"] in {"unknown", "reaches"} and s.get("review") is True)
    }
    return next((a for a in ("reaches", "covered", "unknown") if a in answers), None)


def compare_observations(worker, view, rows):
    """Check a trace against independent static answers in the same view.

    Query once per distinct target, sending no observations. Callers must
    restrict their sample to the indexed scope and check gaps separately.
    An ordinary call needs a matching caller and position. Count unknown
    calls only when the owner would be reviewed. A covered call needs its
    declaration's live obligation. Convention methods such as __len__
    have no call sites by design. Check their explicit convention witness
    and that the caller exists in this view, then count them separately.

    Args:
        worker: Running worker that owns the view.
        view: ID of the snapshot under test.
        rows: Observations with view, owner, target, line and optional range.

    Yields:
        Pairs of (observation, match) grouped by target. A match is
        reaches, covered, unknown or convention. None means unexplained,
        including a stale view, missing target or excluded caller.

    Raises:
        RuntimeError: The worker stopped or timed out.
        OSError: Communication with the worker failed.
    """
    by_target = defaultdict(list)
    for row in rows:
        by_target[row["target"]].append(row)
    known_owners = {}
    for target, calls in sorted(by_target.items()):
        try:
            result = worker.call("impact", view=view, targets=[target])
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
        for row in calls:
            if row["view"] != view:
                yield row, None
                continue
            owner = row["owner"]
            match = _trace_answer(row, sites.get(owner, ()), declarations)
            if convention and not sites:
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

    Args:
        worker: Running worker that owns the view.
        view: View ID the test ran against.
        rows: Iterable of observations from that test.

    Yields:
        Each original observation that compare_observations couldn't match.
        No observations are sent to the worker.

    Raises:
        RuntimeError: The worker stopped or timed out.
        OSError: Communication with the worker failed.
    """
    for row, match in compare_observations(worker, view, rows):
        if match is None:
            yield row
