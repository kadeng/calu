"""Write the config.toml of the scratch codex home anew, with its hooks recorded as trusted.

    python3 trust_codex_hooks.py [TOML]

The scratch codex home is the directory `chome` beside this script; it has to exist. Its
config.toml is **overwritten** with a fixed model and effort, the text TOML and the current
hashes of the hooks. The hashes come from Codex itself: the script runs codex_probe1.py with
that home for the project `proj1` beside this script, and reads them from the probe's log
`trust.log`, which it also overwrites.

It prints the event and the matcher of each hook recorded. A failure of the probe is not
reported: an empty list means that no hook was recorded. If the probe takes longer than 90 s,
the script fails and leaves a config.toml without hashes.
"""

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
