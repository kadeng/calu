"""Standard-library client for the codalu worker, with optional test tracing and scan caching.

The worker only reads source files. scan_package writes its cache in the caller's
chosen directory. Tracing observes the calling thread during an explicit context.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager, suppress
from functools import lru_cache
from pathlib import Path
from threading import Timer


class Worker:
    """Start one codalu process and exchange synchronous requests over pipes.

    Use as a context manager to close both pipes and wait for the child.
    """

    def __init__(self, executable="codalu", request_seconds=60):
        """Start the named binary in serve mode. Kill it if a request exceeds the deadline."""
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
        """Return the running worker."""
        return self

    def __exit__(self, *exc):
        """Close the pipes and reap the worker, killing a stalled child after five seconds."""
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
        """Send one request. A timeout kills the worker and invalidates every handle.

        Returns:
            The result object. Callers must inspect coverage_gaps.

        Raises:
            RuntimeError: The worker timed out, stopped or replied to another request.
            ValueError: The worker rejected the request or returned invalid JSON.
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
        """Return a result or a process-level coverage gap for a tracking client.

        On failure the response has no sites field. Reopen the checkout with a
        new worker and fall back to broad review if the old view is unavailable.
        """
        try:
            return self.call(method, **params)
        except (OSError, RuntimeError, ValueError) as error:
            return {"coverage_gaps": [{"cause": str(error), "method": method, "scope": "worker"}]}

    def _exchange(self, method, params):
        """Write one line to the process and validate its reply.

        Returns:
            The result field of the matching response.

        Raises:
            RuntimeError: The worker stopped or replied to another request.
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
        if reply.get("id") != self.sequence or reply.get("jsonrpc") != "2.0":
            raise RuntimeError("unexpected response from codalu")
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["result"]

    def scan_package(self, directory, cache):
        """Read a package's sources and cache its own attribute names in cache.

        The key includes relative paths, bytes and scanner revision. Only cache
        successful scans. Callers should scan stable installed packages.

        Returns:
            A sorted list of attribute names used in the package.

        Raises:
            ValueError: No source was found or the worker reported a gap.
        """
        directory, cache = Path(directory).resolve(), Path(cache)
        key = hashlib.sha256(b"codalu-attributes-v2")
        files = []
        for root, dirs, names in os.walk(directory, onerror=_raise_io):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(names):
                path = Path(root, name)
                if path.is_symlink() or path.suffix not in (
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
                ):
                    continue
                rel = str(path.relative_to(directory))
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


def _raise_io(error):
    """Propagate a directory read failure instead of accepting an incomplete scan."""
    raise error


@contextmanager
def observations(root, view, source_roots=()):
    """Yield a list of positive Python call edges for a single project snapshot.

    Install a profile hook on the current thread and restore it on exit.
    Use the same import root as the worker. Calls through libraries are
    attributed to the nearest project frame. No arguments or locals are saved.
    A missing observation never rules out a call. Use only on permitted test runs.

    Raises:
        RuntimeError: Another profile hook is already installed.
    """
    root = Path(root).resolve()
    prefixes = sorted(map(Path, source_roots), key=lambda p: len(p.parts), reverse=True)
    if sys.getprofile() is not None:
        raise RuntimeError("another profiler is active")
    rows, seen = [], set()

    @lru_cache(maxsize=8192)
    def symbol(code):
        """Return the worker unit name or None for an external frame."""
        if code.co_name.startswith("<") or not os.path.isabs(code.co_filename):
            return None
        try:
            path = Path(code.co_filename).resolve().relative_to(root)
        except ValueError:
            return None
        for prefix in prefixes:
            if path.is_relative_to(prefix):
                path = path.relative_to(prefix)
                break
        module = ".".join(path.with_suffix("").parts).removesuffix(".__init__")
        return module + "." + code.co_qualname.replace(".<locals>.", ".")

    def profile(frame, event, arg):
        """Append a distinct project edge at entry to a Python function."""
        if event != "call" or not (target := symbol(frame.f_code)):
            return
        caller = frame.f_back
        while caller and not (owner := symbol(caller.f_code)):
            caller = caller.f_back
        if caller:
            edge = (owner, target, caller.f_lineno)
            if edge not in seen:
                seen.add(edge)
                rows.append(dict(view=view, owner=owner, target=target, line=caller.f_lineno))

    sys.setprofile(profile)
    try:
        yield rows
    finally:
        sys.setprofile(None)


def missing_edges(worker, view, rows):
    """Check independent observations against static answers before importing them.

    Match the caller and line. A covered call needs an active obligation.
    No trace data goes to the worker.

    Yields:
        Each unaccounted caller/target pair or missing definition.
    """
    for target in sorted({r["target"] for r in rows}):
        try:
            result = worker.call("impact", view=view, targets=[target])
        except ValueError:
            yield {"target": target, "reason": "definition unavailable"}
            continue
        declarations = {
            o["declaration"] for o in result["obligations"] if o["implementation"] == target
        }
        for row in rows:
            if row["target"] != target:
                continue
            if row["view"] != view or not any(
                s["owner"] == row["owner"]
                and s["line"] <= row["line"] <= s["end_line"]
                and (
                    s["answer"] in {"reaches", "unknown"}
                    or (s["answer"] == "covered" and s["declaration"] in declarations)
                )
                for s in result["sites"]
            ):
                yield row
