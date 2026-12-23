#!/usr/bin/env python3
"""A hook command for the probes: it logs its input and answers from a rules file.

It stands where calu's gate would stand. Each call appends one JSON line to the file `HOOK_LOG`
(the time, the dialect, the event's name, the tool's name, the keys of the input, the input
itself and the answer) and prints the answer the rules file `HOOK_RULES` names for the event
and the tool, or `{}`. The defaults of the two variables are `hook.log` and `hook_rules.json`
beside this script.

The rules file is JSON: {"<dialect>": {"<event name>": {"<tool name or *>": <answer object>}}}.
The dialect is the first argument ("agy", the default, or "codex"), so that one file serves
both programs. The event name is "?" when the input has none. The key `_sleep` of an answer
object is not part of the answer: the hook waits that many seconds before it prints. A rules
file that is missing or not JSON counts as empty.
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.environ.get("HOOK_LOG", os.path.join(HERE, "hook.log"))
RULES = os.environ.get("HOOK_RULES", os.path.join(HERE, "hook_rules.json"))


def main() -> None:
    """Read one hook input from stdin, log it, and print the answer after its `_sleep`."""
    dialect = sys.argv[1] if len(sys.argv) > 1 else "agy"
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        data = {"unparsed": raw[:500]}
    event = data.get("hookEventName") or data.get("hook_event_name") or "?"
    tool = (data.get("toolCall") or {}).get("name") or data.get("tool_name") or ""
    try:
        rules = json.load(open(RULES)).get(dialect, {})
    except OSError:
        rules = {}
    except ValueError:  # two clauses: the machine's own python3 may be older than calu's
        rules = {}
    by_event = rules.get(event, {})
    answer = by_event.get(tool, by_event.get("*", {}))
    delay = answer.pop("_sleep", 0) if isinstance(answer, dict) else 0
    with open(LOG, "a") as log:
        log.write(
            json.dumps(
                {
                    "t": round(time.time(), 2),
                    "dialect": dialect,
                    "event": event,
                    "tool": tool,
                    "keys": sorted(data),
                    "input": data,
                    "answer": answer,
                }
            )
            + "\n"
        )
    if delay:
        time.sleep(delay)
    print(json.dumps(answer))


main()
