"""Record the hooks of the scratch codex home as trusted: their current hashes go into its config.toml."""

import json
import os
import subprocess
import sys

S = os.path.dirname(os.path.abspath(__file__))
base = (
    'model = "gpt-5.6-luna"\nmodel_reasoning_effort = "low"\n'
    + (sys.argv[1] if len(sys.argv) > 1 else "")
    + "\n"
)
open(S + "/chome/config.toml", "w").write(base)
subprocess.run(
    [sys.executable, S + "/codex_probe1.py", S + "/proj1", S + "/trust.log"],
    env={**os.environ, "CODEX_HOME": S + "/chome"},
    capture_output=True,
    timeout=90,
)
hooks = []
for line in open(S + "/trust.log"):
    if " <- " in line and '"hooks":[{' in line:
        hooks = json.loads(line.split(" <- ", 1)[1])["result"]["data"][0]["hooks"]
toml = base
for h in hooks:
    toml += f'[hooks.state."{h["key"]}"]\ntrusted_hash = "{h["currentHash"]}"\n\n'
open(S + "/chome/config.toml", "w").write(toml)
print("trusted", [(h["eventName"], h.get("matcher")) for h in hooks])
