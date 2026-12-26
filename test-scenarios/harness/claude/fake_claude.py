"""A stand-in for Claude Code where calu reads the tools it sends (tests/unit/test_tool_definitions.py).

It is started as Claude Code is, in a directory with a file `requests.json`: a list of
[path, body], where {base} in a path stands for the address of the model and {host} for that address
without its last part. It writes what it was given to `seen.json`, posts the requests one after the
other, whatever the answers, and then waits a minute as a session would.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def main() -> None:
    """Do what the module docstring says."""
    options = dict(zip(sys.argv[1:], sys.argv[2:], strict=False))
    settings = json.loads(Path(options["--settings"]).read_text())
    base = settings["env"]["ANTHROPIC_BASE_URL"]
    seen = {"argv": sys.argv[1:], "settings": settings, "KEY": os.environ.get("KEY")}
    Path("seen.json").write_text(json.dumps(seen))
    for path, body in json.loads(Path("requests.json").read_text()):
        address = path.format(base=base, host=base.rsplit("/", 1)[0])
        request = urllib.request.Request(address, json.dumps(body).encode())
        try:
            urllib.request.urlopen(request, timeout=5).close()
        except urllib.error.HTTPError, OSError:
            pass
    time.sleep(60)


if __name__ == "__main__":
    main()
