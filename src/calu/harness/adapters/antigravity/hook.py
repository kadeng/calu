r"""The `calu-hook` bridge command started by Antigravity CLI (`agy`) for every lifecycle hook.

`agy` spawns this program on every `PreToolUse`, `PostToolUse`, `PreInvocation`, and `Stop`
event. It imports only the Python standard library so startup stays near ~15 ms.

Protocol over the Unix stream socket (`CALU_AGY_HOOK_SOCKET`):
- Client sends one UTF-8 JSON line: `{"token": "<CALU_AGY_HOOK_TOKEN>", "payload": <stdin>}\n`.
- Client keeps the write half open while reading one JSON response line from the server, so
  that if `agy` kills `calu-hook` on `session/cancel`, the server immediately observes EOF
  and cancels any waiting gate escalation.
- If the socket is unset, unreachable, or returns invalid JSON, a `PreToolUse` event answers
  `{"decision": "force_ask", "reason": ...}` so `agy` hands the call to the fail-closed ACP
  permission prompt instead of running fail-open. Other events answer `{}`.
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


def _fallback_answer(payload: Any, reason: str) -> dict[str, Any]:
    """Return the safe fallback response when the session socket cannot be reached.

    Args:
        payload: Parsed hook stdin JSON, if available.
        reason: Short explanation for `PreToolUse` force-ask answers.

    Returns:
        `{"decision": "force_ask", "reason": reason}` for `PreToolUse` events, else `{}`.
    """
    if isinstance(payload, dict) and payload.get("hookEventName") == "PreToolUse":
        return {"decision": "force_ask", "reason": reason}
    return {}


def dispatch(raw_stdin: str, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Forward one hook stdin payload to the session's Unix socket and return its JSON answer.

    Args:
        raw_stdin: Raw JSON string received on standard input from `agy`.
        environ: Environment mapping containing `SOCKET_ENV` and `TOKEN_ENV`; defaults to
            `os.environ`.

    Returns:
        JSON-serialisable dictionary to print on standard output for `agy`.
    """
    env = os.environ if environ is None else environ
    try:
        payload: Any = json.loads(raw_stdin) if raw_stdin.strip() else {}
    except ValueError:
        return {}
    socket_path = env.get(SOCKET_ENV, "").strip()
    token = env.get(TOKEN_ENV, "")
    if not socket_path or not token:
        return _fallback_answer(payload, "calu hook bridge environment is not configured")
    request = (json.dumps({"token": token, "payload": payload}, ensure_ascii=False) + "\n").encode(
        "utf-8"
    )
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(None)
            sock.connect(socket_path)
            sock.sendall(request)
            reader = sock.makefile("rb")
            try:
                line = reader.readline()
            finally:
                reader.close()
    except OSError:
        return _fallback_answer(payload, "calu hook socket is unreachable")
    if not line:
        return _fallback_answer(payload, "calu hook socket closed without answering")
    try:
        answer = json.loads(line.decode("utf-8"))
    except ValueError:
        return _fallback_answer(payload, "calu hook socket returned invalid JSON")
    if not isinstance(answer, dict):
        return _fallback_answer(payload, "calu hook socket returned a non-object answer")
    return answer


def main(argv: list[str] | None = None) -> int:
    """Entry point for the `calu-hook` console script.

    Reads one JSON payload from stdin, forwards it to the session socket, and writes the JSON
    answer line to stdout.

    Args:
        argv: Optional CLI argument list (unused; kept for console-script compatibility).

    Returns:
        Process exit code (0).
    """
    _ = argv
    raw = sys.stdin.read()
    answer = dispatch(raw)
    sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
