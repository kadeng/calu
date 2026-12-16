"""Optional checks for Python review. Neither helper edits a checkout.

Both helpers verify that their input matches a live worker view. The
annotation suggestion uses an in-memory overlay. The type probe writes a
temporary source tree and starts the requested language server with the
caller's environment. Only use an executable and inputs you trust together.
Importing this module has no process or filesystem side effects.
"""

import ast
import asyncio
import json
import os
import re
import signal
import tempfile
from contextlib import suppress
from pathlib import Path


def _matches(worker, view, files):
    """Check whether the supplied buffers describe the requested snapshot.

    Acquire a temporary overlay for comparison and release it even on a mismatch.

    Args:
        worker: Running codalu client.
        view: Live handle for the proposed source contents.
        files: Relative paths mapped to replacement source text.

    Returns:
        True if the overlay preserves the content ID and has no coverage gaps.

    Raises:
        ValueError: The worker rejected the view or paths.
        RuntimeError: The worker stopped or timed out.
        OSError: Communication with the worker failed.
    """
    check = worker.call("view", base=view, files=files)
    try:
        return check["view"] == view and not check["coverage_gaps"]
    finally:
        worker.call("release", view=check["view"])


def suggest_none_returns(worker, view, path, source):
    """Propose narrow return annotations for review without writing any files.

    Consider undecorated functions with single-line headers and a body
    without explicit returns, yields, raises, pass or ellipses. Verify the
    starting contents against the view. Accept a temporary overlay only if
    it parses and the lint message counts change by exactly one missing
    return annotation per edit. This doesn't check the intended semantics.

    Args:
        worker: Running codalu client used to verify both snapshots.
        view: Live ID of the original checkout.
        path: Checkout-relative name of a .py file.
        source: Complete UTF-8 source as text, preserving the original line endings.

    Returns:
        Replacement text, or None for stale input, no candidates or failed checks.

    Raises:
        ValueError: The worker rejected the supplied path or view.
        RuntimeError: The worker stopped or timed out.
        OSError: A worker pipe failed.
    """
    if not path.endswith(".py") or not _matches(worker, view, {path: source}):
        return None
    lines = source.splitlines(keepends=True)
    edits = 0
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (
            node.returns
            or node.decorator_list
            or any(
                isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom, ast.Raise, ast.Pass))
                or (isinstance(n, ast.Constant) and n.value is Ellipsis)
                for n in ast.walk(node)
            )
        ):
            continue
        line = lines[node.lineno - 1]
        if node.body[0].lineno == node.lineno or not line.rstrip().endswith("):"):
            continue
        lines[node.lineno - 1] = line.rstrip()[:-1] + " -> None:" + line[len(line.rstrip()) :]
        edits += 1
    if not edits:
        return None
    replacement = "".join(lines)
    before = worker.call("lint", view=view)["diagnostics"]
    changed = worker.call("view", base=view, files={path: replacement})
    try:
        if changed["coverage_gaps"]:
            return None
        after = worker.call("lint", view=changed["view"])["diagnostics"]
        messages = [d["message"] for d in before]
        for d in after:
            if d["message"] not in messages:
                return None
            messages.remove(d["message"])
        if len(messages) == edits and all(
            m.startswith("missing return annotation") for m in messages
        ):
            return replacement
        return None
    finally:
        worker.call("release", view=changed["view"])


async def _hover(executable, directory, path, position):
    """Ask a local Python language server for one hover result.

    Start the executable on stdio with the temporary project as its
    working directory. Send the document's entire UTF-8 text. On exit
    or cancellation, stop the process group on POSIX and the direct child
    elsewhere, then reap the server. The caller supplies a time limit.

    Args:
        executable: Trusted language-server command accepting --stdio.
        directory: Absolute temporary project root.
        path: Absolute path of the copied Python file.
        position: Zero-based LSP line and UTF-16 character offset.

    Returns:
        The server's hover result, or None for an error or missing result.

    Raises:
        OSError: A file, process or pipe operation failed.
        ValueError: The server returned a malformed message.
        asyncio.IncompleteReadError: The server stopped before the reply was complete.
    """
    process = await asyncio.create_subprocess_exec(
        executable,
        "--stdio",
        cwd=directory,
        start_new_session=os.name == "posix",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def send(**fields):
        """Write and flush one length-prefixed UTF-8 message on the server's stdin.

        Args:
            fields: JSON-compatible fields. The helper supplies jsonrpc.

        Raises:
            OSError: The server's input pipe failed.
            TypeError: A field wasn't JSON-compatible.
        """
        data = json.dumps(dict(jsonrpc="2.0", **fields)).encode()
        process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await process.stdin.drain()

    async def request(number, method, params):
        """Wait for one reply, ignoring notifications and declining server requests.

        Only one request can be outstanding on this connection.

        Args:
            number: Integer request ID for matching the reply.
            method: Language Server Protocol method name.
            params: JSON-compatible parameter object.

        Returns:
            The reply's result, or None when absent.

        Raises:
            OSError: A pipe operation failed.
            ValueError: An invalid frame or JSON payload was received.
            asyncio.IncompleteReadError: The server closed its output mid-message.
        """
        await send(id=number, method=method, params=params)
        while True:
            headers = await process.stdout.readuntil(b"\r\n\r\n")
            length = re.search(rb"(?i)content-length:\s*(\d+)", headers)
            if not length:
                raise ValueError("language server omitted Content-Length")
            size = int(length[1])
            reply = json.loads(await process.stdout.readexactly(size))
            if not isinstance(reply, dict):
                raise ValueError("expected a JSON-RPC object from the language server")
            if "method" in reply and "id" in reply:
                await send(id=reply["id"], error=dict(code=-32601, message="unsupported"))
            elif reply.get("id") == number:
                return reply.get("result")

    try:
        await request(
            1, "initialize", dict(processId=None, rootUri=directory.as_uri(), capabilities={})
        )
        await send(method="initialized", params={})
        doc = dict(uri=path.as_uri())
        await send(
            method="textDocument/didOpen",
            params=dict(
                textDocument=dict(
                    **doc, languageId="python", version=1, text=path.read_bytes().decode()
                )
            ),
        )
        return await request(2, "textDocument/hover", dict(textDocument=doc, position=position))
    finally:
        process.stdin.close()
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        await process.wait()


async def probe_type(worker, view, files, site, executable="basedpyright-langserver", seconds=10):
    """Find a candidate type for a simple receiver the index couldn't resolve.

    Check the complete source mapping against the worker, write just those
    files into a temporary directory and ask the trusted language server
    about one variable. The result is a suggestion. Applying it to a query
    requires an explicit type hint for this view and site.

    Args:
        worker: Running codalu client used to verify the supplied contents.
        view: Live view ID associated with the unresolved use.
        files: Complete map of relative .py or .pyi paths to UTF-8 source text.
        site: An unknown impact row with its path, expression, view and byte offset.
        executable: Server path or command. Defaults to basedpyright-langserver.
        seconds: Time limit for the server exchange in seconds. Defaults to ten.

    Returns:
        A type spelling or None for mismatches, unsupported sites, failed probes
        and server timeouts. The indexed answer is unchanged.

    Raises:
        ValueError: The worker rejected the view or overlay.
        OSError: Communication with the worker failed.
        RuntimeError: The worker stopped or timed out.
    """
    if site.get("answer") != "unknown" or site.get("view") != view:
        return None
    receiver = site.get("expression", "").partition(".")[0]
    if not receiver.isidentifier() or site["path"] not in files:
        return None
    if any(
        Path(p).is_absolute() or ".." in Path(p).parts or Path(p).suffix not in {".py", ".pyi"}
        for p in files
    ):
        return None
    if len(files) != worker.call("stats", view=view)["files"] or not _matches(worker, view, files):
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode())
            source = files[site["path"]].encode()
            offset = site["start"]
            if not source[offset:].startswith(receiver.encode() + b"."):
                return None
            prefix = source[:offset].decode()
            position = dict(
                line=prefix.count("\n"),
                character=len(prefix.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2,
            )
            result = await asyncio.wait_for(
                _hover(executable, root, root / site["path"], position), seconds
            )
            text = result["contents"]["value"]
            match = re.search(r"\b" + re.escape(receiver) + r": ([\w.]+)\s*(?:\n|$)", text)
            return match[1] if match and match[1] not in {"Any", "Unknown"} else None
    except (
        OSError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        return None
