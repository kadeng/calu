#!/usr/bin/env python3
"""A hook command for the probes: it logs its input and answers from a rules file.

It stands where calu's gate would stand. Each call appends one JSON line to `HOOK_LOG` (the
event's name, the tool's name, the keys of the input and the input itself) and prints the
answer the rules file names for the tool, or `{}`.

The rules file is JSON: {"<dialect>": {"<tool name or *>": <answer object>}}. The dialect
is the first argument ("agy" or "codex"), so that one file serves both programs.
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.environ.get("HOOK_LOG", os.path.join(HERE, "hook.log"))
RULES = os.environ.get("HOOK_RULES", os.path.join(HERE, "hook_rules.json"))


def main() -> None:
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
