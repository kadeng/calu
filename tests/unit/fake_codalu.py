"""A scripted stand-in for the `codalu` program, for tests of `calu.codalu`.

It is started as `python fake_codalu.py CONTROL <arguments of codalu>` and speaks codalu's
protocol on its standard input and output, with made-up answers:

- `protocol-version` prints the version the control file names, 4 by default.
- `serve` answers one JSON-RPC request per line. `open` and `view` make a view and count
  its handles as codalu does: `view` without `files` returns the base view again and adds a
  handle, `view` with `files` makes a new one, `release` frees one handle. A request that
  names a view without a handle gets the error -32602. `outline` and `parse` answer with a
  file without units. Every other method gets its own parameters back as `{"echo": {...}}`.

`CONTROL` is a JSON file that the test may rewrite between requests. The worker reads it
before each request:

    {"version": 4}            the protocol version to print
    {"die_on": "impact"}      exit without a reply when this method arrives
    {"hang_on": "impact"}     never answer this method
    {"refuse": "outline"}     answer this method with the error -32602 "unknown file"
    {"slow": {"impact": 0.5}} wait this many seconds before answering this method
    {"unread": [".kt"]}       answer `outline` for a path with such an ending with the
                              error -32602 "unknown file"
    {"opened": {"units": 3}}  add these fields to the reply of `open`

Every request is appended to `CONTROL.log` as one JSON line with the process id, so a test
can see what was sent and by which worker. Nothing else is read or written.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

INVALID_PARAMS = -32602
"""The JSON-RPC error code codalu uses for a view or a file it does not know."""


def control(path: Path) -> dict[str, Any]:
    """Read the control file.

    Args:
        path: The control file.

    Returns:
        Its content; an empty dictionary if the file is missing.
    """
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}


def serve(path: Path) -> None:
    """Answer requests from standard input until it closes (see the module docstring).

    Side effects: writes replies to standard output and appends each request to the log
    next to the control file; may exit or sleep forever when the control file says so.

    Args:
        path: The control file.
    """
    handles: dict[str, int] = {}
    made = 0
    log = path.with_name(path.name + ".log")
    for line in sys.stdin:
        request = json.loads(line)
        method, params = request["method"], request["params"]
        with log.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"pid": os.getpid(), "method": method, "params": params}) + "\n")
        plan = control(path)
        if plan.get("die_on") == method:
            sys.exit(3)
        if plan.get("hang_on") == method:
            time.sleep(3600)
        time.sleep(plan.get("slow", {}).get(method, 0))
        named = [params[key] for key in ("view", "old", "new", "base") if key in params]
        error: str | None = None
        result: dict[str, Any] = {}
        unread = tuple(plan.get("unread", ()))
        if plan.get("refuse") == method:
            error = "unknown file"
        elif any(handles.get(view, 0) < 1 for view in named):
            error = "unknown or released view"
        elif method == "outline" and unread and params["path"].endswith(unread):
            error = "unknown file"
        elif method == "open" or (method == "view" and params.get("files") is not None):
            made += 1
            view = f"view-{os.getpid()}-{made}"
            handles[view] = 1
            result = {"view": view, "coverage_gaps": []}
            if method == "open":
                result.update(plan.get("opened", {}))
        elif method == "view":
            handles[params["base"]] += 1
            result = {"view": params["base"], "coverage_gaps": []}
        elif method == "release":
            handles[params["view"]] -= 1
            result = {"released": params["view"]}
        elif method == "outline":
            result = {"path": params["path"], "module": "m", "units": [], "coverage_gaps": []}
        elif method == "parse":
            result = {"path": params["path"], "units": [], "gaps": []}
        else:
            result = {"echo": params, "handles": dict(handles)}
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        if error is None:
            reply["result"] = result
        else:
            reply["error"] = {"code": INVALID_PARAMS, "message": error}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


def main() -> None:
    """Run the subcommand named on the command line: `protocol-version` or `serve`.

    Side effects: those of `serve`, or one printed line; exits with status 2 for any other
    subcommand.
    """
    path, command = Path(sys.argv[1]), sys.argv[2:]
    if command == ["protocol-version"]:
        print(control(path).get("version", 4))
    elif command == ["serve"]:
        serve(path)
    else:
        sys.exit(2)


if __name__ == "__main__":
    main()
