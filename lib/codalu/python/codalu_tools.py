"""Optional Python review tools. Neither helper edits the checkout.

The language server probe starts an external executable on a temporary copy.
Use it only with a trusted tool and sources that may be shared with that tool.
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
    """Return whether these replacements preserve the view and have no gaps."""
    check = worker.call("view", base=view, files=files)
    try:
        return check["view"] == view and not check["coverage_gaps"]
    finally:
        worker.call("release", view=check["view"])


def suggest_none_returns(worker, view, path, source):
    """Try return annotations on a Python overlay and re-run the worker's linter.

    Limit suggestions to undecorated functions with simple single-line headers,
    no explicit return or yield and a concrete body. Check the original bytes
    and that the new overlay parses and removes exactly the expected diagnostics.
    A reviewer still needs to check the intended contract.

    Returns:
        Replacement file text, or None for stale input or an unverified edit.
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
    """Return hover information from a temporary language server.

    Start the server in a separate process group and terminate that group on exit.
    """
    process = await asyncio.create_subprocess_exec(
        executable,
        "--stdio",
        cwd=directory,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def send(**fields):
        """Write a framed JSON-RPC message."""
        data = json.dumps(dict(jsonrpc="2.0", **fields)).encode()
        process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await process.stdin.drain()

    async def request(number, method, params):
        """Return the response and decline optional server requests."""
        await send(id=number, method=method, params=params)
        while True:
            headers = await process.stdout.readuntil(b"\r\n\r\n")
            size = int(re.search(rb"(?i)content-length:\s*(\d+)", headers)[1])
            reply = json.loads(await process.stdout.readexactly(size))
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
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()


async def probe_type(worker, view, files, site, executable="basedpyright-langserver", seconds=10):
    """Ask basedpyright about one simple receiver on a matching Python view.

    Supply the complete mapping of relative Python paths to UTF-8 text. The
    temporary tree contains just those sources. Only a simple variable hover
    can produce a hint. The worker retains the original unknown answer.

    Returns:
        A type spelling for manual comparison or None on a mismatch or failure.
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
    except (OSError, TimeoutError, ValueError, KeyError, TypeError, asyncio.IncompleteReadError):
        return None
