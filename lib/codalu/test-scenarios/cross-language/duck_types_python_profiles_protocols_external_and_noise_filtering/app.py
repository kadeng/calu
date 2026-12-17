import json
from pathlib import Path
from typing import Any
from io_types import DiskLog
def drain(obj):
    if not obj.closed:
        obj.flush()
def shutdown(handle: Any) -> None:
    handle.close()
def typed(p: Path, log: DiskLog) -> str:
    log.flush()
    json.loads('{}')
    return p.read_text()
