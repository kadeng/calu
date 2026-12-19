"""Probe 1 of `codex app-server`: the handshake and what costs no model call.

It asks for the models, the configured hooks, the account's rate limits and the configuration
requirements, and prints a short digest. The full exchange is in the log file.
"""

import asyncio
import json
import sys

from rpc import Peer


async def main(workdir: str, log: str) -> None:
    async def on_request(method: str, params: object) -> object:
        print("REQUEST FROM SERVER", method, json.dumps(params)[:300])
        return {}

    async def on_notification(method: str, params: object) -> None:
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
