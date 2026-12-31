"""Play a language server that never finishes reading its project.

A test copies this file into an empty directory and starts it as ``program`` of a type checker. It
answers ``initialize``, and appends every message it gets as a line of JSON to ``messages`` in its
own directory. If a file ``end`` is there, it ends after ``initialized``.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    """Serve the messages on standard input until it is closed or the server has to end."""
    source, out = sys.stdin.buffer, sys.stdout.buffer
    while header := source.readline():
        length = int(header.split(b":")[1])
        source.readline()
        message = json.loads(source.read(length))
        with (HERE / "messages").open("a") as log:
            log.write(json.dumps(message) + "\n")
        if message["method"] == "initialize":
            result = {"capabilities": {"positionEncoding": "utf-8"}}
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
            out.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
            out.flush()
        if message["method"] == "initialized" and (HERE / "end").exists():
            return


if __name__ == "__main__":
    main()
