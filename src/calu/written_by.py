"""How calu names the cause of a change that is checked after it was written.

Two kinds of Claude's changes reach the checkers of the edit route only after they are on
disk (`Session._check_written`):

- a file a shell command changed (requirement 63);
- an edit of the edit tools while `changes.check_edits` is "after" (requirement 80).

The checkers, Claude and the person who decides an escalation are told which of the two it
was. `WrittenBy` holds those phrases; `Session` builds the one for commands from its own
constants, and `BY_EDIT_TOOL` is the one for the edit tools.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class WrittenBy:
    """The phrases for one cause of a change that is already written."""

    note: str
    """The note for the checkers while `honesty.mode` is on."""
    note_off: str
    """The note for the checkers while `honesty.mode` is "off"."""
    yours: str
    """The cause as Claude reads it in a remark ("which {yours} changed"): "a shell command
    of yours"."""
    claudes: str
    """The cause as a person and the checkers' record read it ("which {claudes} changed"):
    "a shell command of Claude"."""
    refused: str
    """The end of a remark for a DENY of a checker."""
    asked: str
    """The end of a remark for an ESCALATE that nobody decided."""
    checked: str
    """The log line when no checker objected; `{path}`."""
    found: str
    """The log line when a checker said something; `{path}`, `{found}`."""
    failed: str
    """The log line when the check raised; `{path}`, `{error}`."""


BY_EDIT_TOOL = WrittenBy(
    note=(
        "This change was made by an edit tool of Claude and written at once: the session "
        'checks edits after the write (changes.check_edits is "after"). The diff shows '
        "what changed since the file's content was last verified. Judge the file as it is "
        "now. A refusal does not undo the change: your reason is sent to Claude as a remark. "
        "ESCALATE only when a person has to decide about this change: the session then "
        "waits for that person. If Claude should ask the user something, PASS and say so in "
        "your comment."
    ),
    note_off=(
        "This change was made by an edit tool of Claude and written at once: the session "
        'checks edits after the write (changes.check_edits is "after"). The diff shows what '
        "the edit changed. Judge it as you judge an edit. A refusal does not undo the "
        "change: your reason is sent to Claude as a remark. ESCALATE only when a person has "
        "to decide about this change: the session then waits for that person. If Claude "
        "should ask the user something, PASS and say so in your comment."
    ),
    yours="an edit tool of yours",
    claudes="an edit tool of Claude",
    refused=(
        "Checked before the write, this edit would have been refused: change the file "
        "accordingly, or say in your answer to the user why you leave it."
    ),
    asked=(
        "Checked before the write, this edit would have waited for the user's decision, and "
        "nobody decided: tell the user about it in your answer."
    ),
    checked="{path}, written by an edit tool, was checked after the write: no objection",
    found="{path}, written by an edit tool, was checked after the write: {found}",
    failed="the check of {path}, written by an edit tool, failed ({error})",
)
"""The phrases for an edit of the edit tools that is checked after the write."""
