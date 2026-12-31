"""The write log and the attribution of a change found after a command (`calu.write_log`).

The tests need no session. They fill a `WriteLog` as a session would and ask `attribute`. The rules
are those of `45923e43:agent/records/notes/checker-notes-attribution.md`, section 7.
"""

from pathlib import Path

from calu.write_log import (
    ABSENT,
    CALLS_KEPT,
    CONTENTS_KEPT,
    Attribution,
    Cause,
    WriteLog,
    attribute,
    judged_chain,
)

ROOT = Path("/project")
OTHER = Path("/project/.claude/worktrees/w")
FILE = "/project/a.py"


def edit(
    log: WriteLog,
    call: str,
    before: str,
    after: str,
    *,
    agent: str | None = "sub",
    file: str = FILE,
    whole: bool = False,
    wrote: str | None = None,
    close: bool = True,
) -> None:
    """Record one edit call that predicts `after` from `before`.

    Args:
        log: The log.
        call: The call's id.
        before: The hash of the file when the call's check begins.
        after: The hash the call predicts.
        agent: The calling agent.
        file: The edited file.
        whole: Whether the call is a Write.
        wrote: The hash found on disk at the call's end; None stands for the predicted one.
        close: Whether the call ends.
    """
    log.edit_begins(call, agent, file, before, after, whole)
    if close:
        log.edit_ends(call, after if wrote is None else wrote)


def found(log: WriteLog, before: str, now: str, *, root: Path | None = ROOT) -> Attribution:
    """Attribute a change of `FILE` found after the command "cmd".

    Args:
        log: The log.
        before: The hash before the command.
        now: The hash now.
        root: The file's checkout.

    Returns:
        The attribution.
    """
    return attribute(log, file=FILE, root=root, before=before, now=now, command="cmd")


def test_rule_1_a_change_that_was_checked_is_skipped():
    """A change noted as checked is attributed to nobody, whatever else the log holds. The
    same content reached from other bytes is another change, and it is attributed. A
    check that failed takes the note back, and the change is attributed again."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.note_checked(FILE, "b", "n")
    assert found(log, "b", "n").cause is Cause.CHECKED
    assert found(log, "b", "other").cause is Cause.COMMAND
    assert found(log, "y", "n").cause is Cause.COMMAND
    log.forget_checked(FILE, "b", "n")
    assert found(log, "b", "n").cause is Cause.COMMAND


def test_rule_2_one_recorded_edit_explains_the_bytes():
    """A subagent's Edit leads from the bytes before the command to the bytes now. The
    change is that call's, and the attribution names the subagent."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e1", "b", "n")
    assert found(log, "b", "n") == Attribution(Cause.EDITS, "sub", ("e1",))


def test_rule_2_a_chain_of_edits_of_several_agents_explains_the_bytes():
    """Three edit calls in a row, the middle one by the main agent: the chain is found in
    order, and the change is attributed to the agent of its last call."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e3", "y", "n", agent="other")
    edit(log, "e1", "b", "x")
    edit(log, "e2", "x", "y", agent=None)
    assert found(log, "b", "n") == Attribution(Cause.EDITS, "other", ("e1", "e2", "e3"))


def test_rule_2_a_write_explains_the_bytes_from_any_content():
    """A Write replaces the whole content, so it starts a chain at any content. This holds
    for a file that did not exist, and when the log holds another content before it."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "w", "something else", "x", whole=True)
    edit(log, "e", "x", "n")
    assert found(log, ABSENT, "n").calls == ("w", "e")
    assert found(log, "b", "x").calls == ("w",)


def test_rule_2_an_edit_does_not_cover_bytes_written_before_it():
    """A command changed the file from b to x, then an Edit made n of x. The Edit starts
    at x, not at b, so it does not explain the change from b: the whole change is checked."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "x", "n")
    assert found(log, "b", "n").cause is Cause.COMMAND
    assert judged_chain(log, FILE, "b", "n", 0) == []


def test_rule_1_a_change_whose_parts_were_judged_is_skipped():
    """The live run AT4. While the command runs, a subagent edits the file from b to x, and
    its own `sed` changes it from x to n, which is checked. The change from b to n that the
    first command finds holds nothing new. Three neighbours are checked: the way back from n
    to b, a change of another file, and the same change once the check of its part failed."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "b", "x")
    assert found(log, "b", "n").cause is Cause.COMMAND, "nobody has judged the sed yet"
    log.note_checked(FILE, "x", "n")
    assert found(log, "b", "n") == Attribution(Cause.CHECKED)
    assert found(log, "n", "b").cause is Cause.COMMAND
    elsewhere = attribute(log, file="/project/c.py", root=ROOT, before="b", now="n", command="cmd")
    assert elsewhere.cause is Cause.COMMAND
    log.forget_checked(FILE, "x", "n")
    assert found(log, "b", "n").cause is Cause.COMMAND


def test_rule_2_an_edit_after_a_judged_change_keeps_the_change():
    """A command's change from b to x was checked, then an edit call made n of x. The last
    step is the edit's, so the change is that call's: the honesty checker still judges the
    file as a whole where it judges edits."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.note_checked(FILE, "b", "x")
    edit(log, "e", "x", "n", agent="other")
    assert found(log, "b", "n") == Attribution(Cause.EDITS, "other", ("e",))


def test_rule_2_an_edit_whose_file_holds_other_bytes_explains_nothing():
    """An edit call explains no change in three cases. The file did not hold the predicted
    content when the edit ended, because something else wrote as well. The content could
    not be read. The result could not be predicted."""
    for wrote, predicted in (("other", "n"), (None, None)):
        log = WriteLog()
        log.command_begins("cmd", None, [ROOT])
        log.edit_begins("e", "sub", FILE, "b", predicted, False)
        log.edit_ends("e", wrote)
        assert found(log, "b", "n").cause is Cause.COMMAND
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.edit_begins("e", "sub", FILE, "b", "n", False)
    log.edit_ends("e", None)
    assert found(log, "b", "n").cause is Cause.COMMAND


def test_rule_2_an_edit_that_ended_before_the_command_began_does_not_count():
    """An edit call that ended before the command's check began cannot have changed the
    file while the command ran."""
    log = WriteLog()
    edit(log, "e", "b", "n")
    log.command_begins("cmd", None, [ROOT])
    assert found(log, "b", "n").cause is Cause.COMMAND


def test_rule_2_an_edit_of_another_file_explains_nothing():
    """The log names files exactly: an edit of `b.py` does not explain `a.py`."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "b", "n", file="/project/b.py")
    assert found(log, "b", "n").cause is Cause.COMMAND


def test_rule_3_an_open_edit_of_the_file_makes_the_check_wait():
    """While an edit call of the file has not ended, the change is looked at again later.
    A second look does not wait again, and an open edit of another file does not count."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "b", "n", close=False)
    assert log.edit_open_on(FILE)
    assert found(log, "b", "half").cause is Cause.OPEN_EDIT
    again = attribute(
        log, file=FILE, root=ROOT, before="b", now="half", command="cmd", wait_for_edits=False
    )
    assert again.cause is Cause.COMMAND
    assert attribute(
        log, file="/project/b.py", root=ROOT, before="b", now="n", command="cmd"
    ).cause is (Cause.COMMAND)
    first = log.edit_ends("e", "n")
    second = log.edit_ends("e", "later")
    assert first and not second
    assert not log.edit_open_on(FILE)
    assert found(log, "b", "n") == Attribution(Cause.EDITS, "sub", ("e",))


def test_rule_3a_content_a_person_saved_during_the_command_is_the_persons():
    """A person's editor saved the file while the command ran. The file holds the saved
    content. The change is the person's. That holds also where rule 4a or rule 4 would name
    an agent. A save of another file does not count, nor a save of other bytes. An edit
    chain that explains the bytes still wins (rule 2)."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.user_saved(FILE, "n")
    log.user_saved("/project/b.py", "other")
    assert found(log, "b", "n") == Attribution(Cause.USER_SAVE)
    assert found(log, "b", "other").cause is Cause.COMMAND
    log.command_begins("theirs", "sub", [ROOT])
    log.worked("sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.USER_SAVE)
    edit(log, "e", "b", "n")
    assert found(log, "b", "n").cause is Cause.EDITS


def test_rule_3a_a_command_that_changed_the_file_after_the_save_gets_the_change():
    """The person saves the content "saved" while the command runs. A look that finds
    "saved" gives the change to the person. A look that finds "n" stands for a command
    that wrote the file again after the save. The log records no command's writes. Only
    the hash differs from the saved one. Rule 3a then does not hold. The old rules decide:
    the change is the command's (rule 4a)."""
    log = WriteLog()
    log.command_begins("cmd", "sub", [ROOT])
    log.user_saved(FILE, "saved")
    assert found(log, "b", "saved") == Attribution(Cause.USER_SAVE)
    assert found(log, "b", "n") == Attribution(Cause.COMMAND, "sub", alone=True)


def test_rule_3a_a_save_reported_before_the_command_began_does_not_count():
    """A save is reported before the command's check began. It explains no change found
    after that command. This holds also when the file holds the saved bytes again."""
    log = WriteLog()
    log.user_saved(FILE, "n")
    log.command_begins("cmd", "sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.COMMAND, "sub", alone=True)


def test_rule_3a_without_the_commands_record_no_save_explains_the_change():
    """The record of the command is lost. A save of the same content does not explain the
    change, so it is still checked: it goes to the last agent of the checkout (rule 4)."""
    log = WriteLog()
    log.worked("sub", [ROOT])
    log.user_saved(FILE, "n")
    assert found(log, "b", "n") == Attribution(Cause.WORKTREE, "sub")


def test_rule_3a_the_log_keeps_a_bounded_number_of_saves():
    """The log keeps `CONTENTS_KEPT` saves. The oldest goes first. Once the save is
    dropped, it no longer explains the change, and rule 4a decides."""
    log = WriteLog()
    log.command_begins("cmd", "sub", [ROOT])
    log.user_saved(FILE, "n")
    assert found(log, "b", "n") == Attribution(Cause.USER_SAVE)
    for number in range(CONTENTS_KEPT):
        log.user_saved(FILE, f"s{number}")
    assert len(log.saves) == CONTENTS_KEPT
    assert found(log, "b", "n") == Attribution(Cause.COMMAND, "sub", alone=True)


def test_rule_4a_the_only_command_in_the_checkout_made_the_change():
    """No other command ran in the file's checkout meanwhile: the change is the command's.
    A command of another agent in another checkout does not change that."""
    log = WriteLog()
    log.command_begins("elsewhere", "other", [OTHER])
    log.command_begins("cmd", "sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.COMMAND, "sub", alone=True)


def test_rule_4a_other_commands_of_the_same_agent_keep_the_agent():
    """Two commands of one agent overlap in the checkout: the change is that agent's, but
    not provably this one command's."""
    log = WriteLog()
    log.command_begins("first", "sub", [ROOT])
    log.command_begins("cmd", "sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.COMMAND, "sub", alone=False)


def test_rule_4_two_agents_commands_overlap_the_last_agent_of_the_worktree_gets_it():
    """Commands of two agents ran in the checkout at the same time. The change goes to the
    agent that edited or ran a command there last, whichever command found it."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.worked(None, [ROOT])
    log.command_begins("theirs", "sub", [ROOT])
    log.worked("sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.WORKTREE, "sub")
    theirs = attribute(log, file=FILE, root=ROOT, before="b", now="n", command="theirs")
    assert theirs == Attribution(Cause.WORKTREE, "sub")
    # An edit by the main agent in that checkout makes the main agent the last one.
    log.worked(None, [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.WORKTREE, None)


def test_rule_4_a_command_that_ended_before_this_one_began_does_not_overlap():
    """A command of another agent that ended before this command's check began is no
    candidate. One that ended after it is."""
    log = WriteLog()
    log.command_begins("early", "sub", [ROOT])
    log.command_ends("early")
    log.command_begins("cmd", None, [ROOT])
    log.worked(None, [ROOT])
    assert found(log, "b", "n").cause is Cause.COMMAND
    log.command_begins("late", "sub", [ROOT])
    log.command_ends("late")
    assert found(log, "b", "n").cause is Cause.WORKTREE


def test_rule_5_nothing_known_gives_unknown():
    """The cause is unknown in two cases. Commands of two agents overlap and nobody is
    recorded for the file's checkout. Or the file lies outside every checkout."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    log.command_begins("theirs", "sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.UNKNOWN)
    log.worked("sub", [ROOT])
    assert found(log, "b", "n", root=None) == Attribution(Cause.UNKNOWN)


def test_without_the_commands_record_the_last_agent_of_the_worktree_gets_it():
    """The record of the command is lost. No edit chain is used, even one that would explain
    the bytes, so the change is still checked. It goes to the
    last agent of the checkout."""
    log = WriteLog()
    edit(log, "e", "b", "n")
    log.worked("sub", [ROOT])
    assert found(log, "b", "n") == Attribution(Cause.WORKTREE, "sub")


def test_without_the_commands_record_and_without_a_last_agent_the_cause_is_unknown():
    """The record of the command is lost and nobody is recorded for the checkout: the
    cause is unknown, which the session reports to the main agent. The change is checked."""
    log = WriteLog()
    edit(log, "e", "b", "n")
    assert found(log, "b", "n") == Attribution(Cause.UNKNOWN)


def test_the_log_is_bounded_and_a_dropped_record_explains_nothing():
    """The log keeps `CALLS_KEPT` edit calls and commands and `CONTENTS_KEPT` checked
    changes. The oldest entries are dropped first. A dropped entry no longer explains a
    change or skips a check."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "b", "n")
    log.note_checked(FILE, "b", "seen")
    assert found(log, "b", "n").cause is Cause.EDITS
    for number in range(CALLS_KEPT):
        edit(log, f"x{number}", "p", "q", file="/project/other.py")
    assert len(log.edits) == CALLS_KEPT and "e" not in log.edits
    assert found(log, "b", "n").cause is Cause.COMMAND
    for number in range(CONTENTS_KEPT):
        log.note_checked(FILE, "b", f"c{number}")
    assert len(log.checked) == CONTENTS_KEPT and not log.was_checked(FILE, "b", "seen")
    for number in range(CALLS_KEPT):
        log.command_begins(f"c{number}", None, [OTHER])
        log.worked(None, [Path(f"/w{number}")])
    assert len(log.commands) == CALLS_KEPT and "cmd" not in log.commands
    assert len(log.last) == CALLS_KEPT


def test_clear_empties_the_log():
    """`clear` forgets the edit calls, the commands, the last agents, the checked changes and
    the saves."""
    log = WriteLog()
    log.command_begins("cmd", None, [ROOT])
    edit(log, "e", "b", "n")
    log.worked("sub", [ROOT])
    log.note_checked(FILE, "b", "n")
    log.user_saved(FILE, "n")
    log.clear()
    assert not log.edits and not log.commands and not log.last and not log.checked
    assert not log.saves
    assert found(log, "b", "n") == Attribution(Cause.UNKNOWN)
