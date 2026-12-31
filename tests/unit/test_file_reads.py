"""Which files and lines a tool call reads (`calu.file_reads`), and `file.read` events."""

from pathlib import Path

import pytest

from calu import file_reads
from calu.file_reads import MAX_READS, ReadRange
from calu.harness import registry


def reads_of(tool: str, given: dict[str, object], cwd: Path) -> list[ReadRange]:
    """Decode a call of Claude Code and return what it reads.

    Args:
        tool: The tool.
        given: Its input.
        cwd: Where it runs.

    Returns:
        The reads.
    """
    return file_reads.reads_of(registry.get("claude").tools.call(tool, given, cwd), cwd)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    """A project with `a.py` (40 lines) and `src/calu/homes.py` (100 lines).

    Args:
        tmp_path: pytest's directory for the test.

    Returns:
        The project directory, resolved.
    """
    (tmp_path / "src" / "calu").mkdir(parents=True)
    (tmp_path / "a.py").write_text("".join(f"{n}\n" for n in range(1, 41)), encoding="utf-8")
    homes = tmp_path / "src" / "calu" / "homes.py"
    homes.write_text("".join(f"{n}\n" for n in range(1, 101)), encoding="utf-8")
    return tmp_path.resolve()


def lines(command: str, work: Path) -> list[tuple[str, int, int | None]]:
    """Give the reads of a shell command as (path relative to `work`, first, last).

    Args:
        command: The command line.
        work: The directory it starts in.

    Returns:
        One tuple per read.
    """
    return [
        (str(read.path.relative_to(work)), read.start_line, read.end_line)
        for read in reads_of("Bash", {"command": command}, work)
    ]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("sed -n '10,20p' a.py", [("a.py", 10, 20)]),
        ("sed -n 5p a.py", [("a.py", 5, 5)]),
        ("sed -n '3,+4p' a.py", [("a.py", 3, 7)]),
        ("sed -n '30,$p' a.py", [("a.py", 30, None)]),
        ("sed -n -e '2,4p' a.py", [("a.py", 2, 4)]),
        ("cd src && sed -n '10,20p' calu/homes.py", [("src/calu/homes.py", 10, 20)]),
        ("cd src/calu; sed -n 50,60p homes.py", [("src/calu/homes.py", 50, 60)]),
        ("head -n 30 a.py", [("a.py", 1, 30)]),
        ("head -5 a.py", [("a.py", 1, 5)]),
        ("head a.py", [("a.py", 1, 10)]),
        ("tail -n 5 a.py", [("a.py", 36, 40)]),
        ("tail -3 a.py", [("a.py", 38, 40)]),
        ("tail -n +30 a.py", [("a.py", 30, None)]),
        ("awk 'NR>=3 && NR<=9' a.py", [("a.py", 3, 9)]),
        ("awk 'NR==12' a.py", [("a.py", 12, 12)]),
        ("awk 'NR>5 && NR<8' a.py", [("a.py", 6, 7)]),
        ("awk 'NR==5,NR==10' a.py", [("a.py", 5, 10)]),
        ("awk 'NR == 5 , NR == 10 {print NR}' a.py", [("a.py", 5, 10)]),
        ("awk 'NR==10,NR==5' a.py", [("a.py", 10, None)]),  # never meets its end
        ("awk 'NR>5,NR==10' a.py", [("a.py", 6, None)]),  # starts again at line 11
        ("bat -r 4:8 a.py", [("a.py", 4, 8)]),
        ("cat -n a.py", [("a.py", 1, None)]),
        ("nl -ba src/calu/homes.py | head -n 40", [("src/calu/homes.py", 1, 40)]),
        ("cat -n a.py | sed -n 12,15p", [("a.py", 12, 15)]),
        ("sed -n 5p a.py; tail -5 a.py", [("a.py", 5, 5), ("a.py", 36, 40)]),
    ],
)
def test_the_usual_commands_that_print_lines_of_a_file_are_read(
    command: str, expected: list[tuple[str, int, int | None]], work: Path
) -> None:
    """`sed -n`, `head`, `tail`, `awk 'NR...'`, `bat -r` and the whole-file printers give
    their lines, also after `cd` and through a pipe into a command without a file."""
    assert lines(command, work) == expected


@pytest.mark.parametrize(
    "command",
    [
        "sed -i 's/1/2/' a.py",  # writes
        "sed -n '/def/p' a.py",  # no line range with -n: not a read of lines here
        "grep -n x a.py",  # not a printer of lines
        "head -3 missing.py",  # no such file
        "cat",  # no file
        "awk '{print $1}' a.py",  # no NR selection
        "",
    ],
)
def test_other_commands_read_nothing(command: str, work: Path) -> None:
    assert lines(command, work) == []


def test_the_read_tool_names_its_lines_and_another_tool_reads_nothing(work: Path) -> None:
    """`offset` is the first line and `limit` the number of lines; without them the tool
    reads 2000 lines from line 1."""
    a = work / "a.py"
    assert reads_of("Read", {"file_path": str(a), "offset": 10, "limit": 5}, work) == [
        ReadRange(a, 10, 14)
    ]
    assert reads_of("Read", {"file_path": "a.py"}, work) == [ReadRange(a, 1, 2000)]
    assert reads_of("Read", {"file_path": str(work / "nope.py")}, work) == []
    assert reads_of("Grep", {"pattern": "x", "path": str(a)}, work) == []


def test_a_command_gives_at_most_a_few_reads_without_repeats(work: Path) -> None:
    for n in range(MAX_READS + 3):
        (work / f"f{n}.txt").write_text("x\n", encoding="utf-8")
    many = " ".join(f"f{n}.txt" for n in range(MAX_READS + 3))
    assert len(reads_of("Bash", {"command": f"cat {many}"}, work)) == MAX_READS
    assert lines("cat a.py a.py", work) == [("a.py", 1, None)]


@pytest.mark.anyio
async def test_the_session_sends_file_read_after_a_successful_call_only(work: Path) -> None:
    """A `Read` and a `sed` that succeed send one `file.read` each, with the path relative
    to the workspace; a failed call sends none."""
    import anyio

    from calu.protocol.messages import ChatSendParams, FileRead, TurnResult
    from tests.unit.helpers import make_session

    session, rec, _ = make_session(
        work,
        [
            [
                {"tool": "Read", "input": {"file_path": str(work / "a.py"), "offset": 3}},
                {"tool": "Bash", "input": {"command": "sed -n 7,9p a.py"}, "result": "7"},
                {"tool": "Bash", "input": {"command": "head -n 2 a.py"}, "fails": True},
            ]
        ],
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="read"))
        await rec.wait_for(TurnResult)
        await session.stop()
    assert [(e.path, e.start_line, e.end_line) for e in rec.of(FileRead)] == [
        ("a.py", 3, 2002),
        ("a.py", 7, 9),
    ]


@pytest.mark.parametrize("refused", ["tool.files", "tool.use"])
@pytest.mark.anyio
async def test_a_client_sink_that_fails_does_not_stop_the_reads(work: Path, refused: str) -> None:
    """The sink raises for the links of a command's files (`tool.files`), or for the call
    itself. The session still sends `file.read` for what the command read."""
    import anyio

    from calu.protocol.messages import ChatSendParams, Event, FileRead, TurnResult
    from tests.unit.helpers import Recorder, make_session

    class Failing(Recorder):
        """A recorder that refuses the events of one method."""

        async def __call__(self, event: Event) -> None:
            """Record the event, or raise.

            Args:
                event: The event.

            Raises:
                RuntimeError: For an event of the refused method.
            """
            if event.method == refused:
                raise RuntimeError("the client is gone")
            await super().__call__(event)

    session, _, _ = make_session(
        work, [[{"tool": "Bash", "input": {"command": "sed -n 7,9p a.py"}, "result": "7"}]]
    )
    rec = Failing()
    session.emit = rec
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="read"))
        await rec.wait_for(TurnResult)
        await session.stop()
    assert [(e.path, e.start_line, e.end_line) for e in rec.of(FileRead)] == [("a.py", 7, 9)]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cat a.py | tail -n 5", [("a.py", 36, 40)]),
        ("head -n 20 a.py | tail -n 5", [("a.py", 16, 20)]),
        ("sed -n 10,20p a.py | tail -n 3", [("a.py", 18, 20)]),
        ("sed -n 10,12p a.py | tail -n 30", [("a.py", 10, 12)]),
        ("head -n 90 a.py | tail -n 5", [("a.py", 36, 40)]),
        ("tail -n +30 a.py | tail -n 2 | head -n 1", [("a.py", 39, 39)]),
    ],
)
def test_tail_in_a_pipe_reads_the_last_lines_of_what_it_gets(
    command: str, expected: list[tuple[str, int, int | None]], work: Path
) -> None:
    """The last lines are counted from the end of the earlier read, or from the end of the file
    if that comes first, and never reach before the earlier read's first line."""
    assert lines(command, work) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cat a.py && uv run pytest 2>&1 | tail -5", [("a.py", 1, None)]),
        ("cat a.py; uv run pytest | head -n 5", [("a.py", 1, None)]),
        ("sed -n 10,20p a.py; git log | tail -n 3", [("a.py", 10, 20)]),
        ("cat a.py | grep l1 | tail -n 5", [("a.py", 1, None)]),
        ("cat a.py | grep l1 | cat | tail -n 5", [("a.py", 1, None)]),
        ("cat a.py | awk '/l1/' | tail -n 5", [("a.py", 1, None)]),
        ("head -n 20 a.py | tail -n 5 | grep l1 | head -n 1", [("a.py", 16, 20)]),
        ("cat a.py; cat missing.py | tail -n 5", [("a.py", 1, None)]),
        ("git log | tail -n 3; cat a.py | tail -n 5", [("a.py", 36, 40)]),
    ],
)
def test_a_command_that_does_not_get_the_read_does_not_narrow_it(
    command: str, expected: list[tuple[str, int, int | None]], work: Path
) -> None:
    """The input of `tail` or `head` is the output of another command here, not the lines of the
    file as the read has them."""
    assert lines(command, work) == expected


def test_tail_in_a_pipe_of_a_file_too_large_to_count(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A known last line is enough; without one the earlier read stays as it is."""
    monkeypatch.setattr(file_reads, "TAIL_COUNT_LIMIT", 10)
    assert lines("head -n 20 a.py | tail -n 5", work) == [("a.py", 16, 20)]
    assert lines("sed -n '7,$p' a.py | tail -n 5", work) == [("a.py", 7, None)]


def test_only_bat_takes_a_line_range_with_r(work: Path) -> None:
    """`less -r` shows raw control characters and is followed by the file."""
    assert lines("less -r a.py", work) == [("a.py", 1, None)]
    assert lines("batcat -r 4:8 a.py", work) == [("a.py", 4, 8)]
