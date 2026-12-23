"""What `extensions/android/scripts/dev.sh` prints when it is run without a known command.

The usage text is the comment at the top of the script. The script stops after it, so these
tests start no container.
"""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "extensions" / "android" / "scripts" / "dev.sh"


@pytest.mark.parametrize("arguments", [[], ["no-such-command", "up"]])
def test_the_usage_is_the_whole_comment_at_the_top_of_the_script(arguments: list[str]) -> None:
    """The text has every line of the comment without its `#`, and nothing of the code below."""
    comment: list[str] = []
    for line in SCRIPT.read_text(encoding="utf-8").splitlines()[1:]:
        if not line.startswith("#"):
            break
        comment.append(line.removeprefix("#").removeprefix(" "))
    done = subprocess.run(
        ["bash", str(SCRIPT), *arguments], capture_output=True, text=True, check=False
    )
    assert done.returncode == 2
    assert done.stdout.splitlines() == comment
    assert "CALU_ANDROID_NETWORK" in done.stdout
