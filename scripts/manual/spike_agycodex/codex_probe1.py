"""Probe 1 of `codex app-server`: the handshake and what costs no model call.

    python3 codex_probe1.py WORKDIR LOG

It asks for the models, the hooks configured for WORKDIR, the account's rate limits, the
configuration requirements and the permission profiles, and prints a short digest. The full
exchange is in LOG, which is overwritten.
"""

import asyncio
import json
import sys

from rpc import Peer


async def main(workdir: str, log: str) -> None:
    """Start `codex app-server` as a child, send the requests, print the digest and end it.

    A failed request after the model list is printed, and the next one follows.

    Args:
        workdir: The child's working directory, and the one whose hooks are listed.
        log: The file for the full exchange; an existing one is overwritten.

    Raises:
        RuntimeError: If the handshake or the model list is answered with an error.
        TimeoutError: If one of these two gets no answer in time.
    """

    async def on_request(method: str, params: object) -> object:
        """Print a request of the server and answer it with an empty object.

        Args:
            method: The method the server called.
            params: Its parameters.

        Returns:
            An empty dictionary, whatever was asked.
        """
        print("REQUEST FROM SERVER", method, json.dumps(params)[:300])
        return {}

    async def on_notification(method: str, params: object) -> None:
        """Print the beginning of a notification of the server.

        Args:
            method: The method of the notification.
            params: Its parameters.
        """
        print("note", method, json.dumps(params)[:200])

    peer = Peer(log, on_request, on_notification)
    await peer.start("codex", "app-server", cwd=workdir)
    hello = await peer.request(
        "initialize",
        {
            "clientInfo": {"name": "probe", "title": "probe", "version": "0.0.1"},
            "capabilities": {"experimentalApi": True},
        },
    )
    print("initialize ->", json.dumps(hello)[:600])
    await peer.notify("initialized")
    models = await peer.request("model/list", {})
    for model in models.get("data", [])[:20]:
        efforts = [e.get("reasoningEffort") for e in model.get("supportedReasoningEfforts", [])]
        print("model", model.get("id"), "| default", model.get("isDefault"), "| efforts", efforts)
    for method, params in [
        ("hooks/list", {"cwds": [workdir]}),
        ("account/rateLimits/read", None),
        ("configRequirements/read", None),
        ("permissionProfile/list", {}),
    ]:
        try:
            answer = await peer.request(method, params)
            print(method, "->", json.dumps(answer)[:900])
        except Exception as error:
            print(method, "FAILED", str(error)[:400])
    await peer.close()


asyncio.run(main(sys.argv[1], sys.argv[2]))
