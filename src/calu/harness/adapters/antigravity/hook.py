r"""The hook command that Antigravity CLI (`agy`) starts for every tool call and model call.

`agy` writes the hook's input to stdin and reads the answer from stdout. This program passes
both through to the calu session over a Unix socket. It imports only the standard library,
because it starts for every event: a round trip takes about 70 ms, most of it Python's start.

Protocol over the socket (`CALU_AGY_HOOK_SOCKET`):

- One line each way: `{"token": "<CALU_AGY_HOOK_TOKEN>", "payload": <stdin>}\n`, then the answer.
- The connection stays open while the answer is awaited. When `agy` kills this program, for
  example on an interrupt, calu sees it close and drops the question to the person.
- Without an answer (no socket, a closed one, no valid JSON) a `PreToolUse` event is answered
  with `force_ask`: `agy` then asks calu over ACP. Without it `agy` would run the call.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from collections.abc import Mapping
from typing import Any

SOCKET_ENV = "CALU_AGY_HOOK_SOCKET"
"""Environment variable naming the session's Unix domain socket."""

TOKEN_ENV = "CALU_AGY_HOOK_TOKEN"
"""Environment variable carrying the per-session bearer token for the hook socket."""


def _ask(payload: dict[str, Any], environ: Mapping[str, str]) -> dict[str, Any]:
    """Send a payload to the session and wait for its answer, as long as that takes.

    Args:
        payload: The hook's input.
        environ: Environment with `SOCKET_ENV` and `TOKEN_ENV`.

    Returns:
        The answer.

    Raises:
        OSError: If the session cannot be reached.
        ValueError: If it closed the connection or answered something else than an object.
    """
    request = json.dumps({"token": environ.get(TOKEN_ENV, ""), "payload": payload})
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(environ.get(SOCKET_ENV, ""))
        sock.sendall(request.encode("utf-8") + b"\n")
        with sock.makefile("rb") as reader:
            answer = json.loads(reader.readline())
    if not isinstance(answer, dict):
        raise ValueError("not an object")
    return answer


def dispatch(raw_stdin: str, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Answer one hook event.

    Args:
        raw_stdin: What `agy` wrote to stdin.
        environ: Environment mapping; None uses `os.environ`.

    Returns:
        The session's answer. Without one, `{}` for an event other than `PreToolUse`, and
        `force_ask` for `PreToolUse` and for input that is no JSON object, whose event is unknown.
    """
    payload: Any = None
    try:
        payload = json.loads(raw_stdin)
        return _ask(payload, os.environ if environ is None else environ)
    except (OSError, ValueError) as exc:
        if isinstance(payload, dict) and payload.get("hookEventName") != "PreToolUse":
            return {}
        return {"decision": "force_ask", "reason": f"the session did not answer the hook ({exc})"}


def main() -> None:
    """Read the event from stdin and print the answer."""
    print(json.dumps(dispatch(sys.stdin.read())))


if __name__ == "__main__":
    main()
