"""Which language server reads which files, and where a session finds it.

The reference index asks a language server which places use a unit
(`calu.refindex.navigator`). Each language has its own server. A session uses the server
of the language of the unit that changed, if the project has one: calu installs none. A
language server is a development dependency of the project a session works in, like a
linter (the owner, requirements 57 and 58).

`KNOWN` lists the servers calu knows by name, so that a project needs no setting for them.
`honesty.language_servers` names a server for any other file ending, or another command for
a known one.

How far a server is believed depends on what was measured. Only the Python entry was
measured on a large project (`agent/records/notes/spike-results.md`) and has a ready
message, so only its answers can be complete and can show that a place means another unit.
Every other server is used for two things: the uses it confirms, and its outline of a file,
which names the function, method or class around a use. A trial with TypeScript's server on
2026-11-29 showed why: asked right away it reported no reference, and it resolved a call of
an imported function to the import line, which would have dismissed a real use.
"""

import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ServerKind:
    """The language server of one language."""

    language: str
    """The protocol's language id, e.g. "python" or "rust"."""
    suffixes: tuple[str, ...]
    """The endings of the file names the server reads."""
    command: tuple[str, ...]
    """The program and its arguments; the server speaks the protocol on stdin and stdout."""
    project_bins: tuple[str, ...] = ()
    """Directories of the project, relative to it, in which the program is looked for first:
    where the project's own tools are installed."""
    ready_log: str = ""
    """A regular expression for the log message with which the server says that it has read
    the project; "" if none is known. A server without one is never taken as ready: it
    confirms uses and outlines files, but an answer of it is not complete, and no place is
    dismissed because of it (`NavigatorIndex.resolve_blocking`)."""


KNOWN: tuple[ServerKind, ...] = (
    ServerKind(
        "python",
        (".py", ".pyi"),
        ("basedpyright-langserver", "--stdio"),
        (".venv/bin",),
        r"Found \d+ source files?",
    ),
    ServerKind(
        "typescript",
        (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"),
        ("typescript-language-server", "--stdio"),
        ("node_modules/.bin",),
    ),
    ServerKind("rust", (".rs",), ("rust-analyzer",)),
    ServerKind("cpp", (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp"), ("clangd",)),
    ServerKind("go", (".go",), ("gopls",)),
    ServerKind("java", (".java",), ("jdtls",)),
    ServerKind("kotlin", (".kt", ".kts"), ("kotlin-language-server",)),
    ServerKind(
        "shellscript", (".sh", ".bash"), ("bash-language-server", "start"), ("node_modules/.bin",)
    ),
    ServerKind("ruby", (".rb",), ("ruby-lsp",)),
    ServerKind("csharp", (".cs",), ("csharp-ls",)),
    ServerKind("swift", (".swift",), ("sourcekit-lsp",)),
    ServerKind("lua", (".lua",), ("lua-language-server",)),
    ServerKind("zig", (".zig",), ("zls",)),
    ServerKind("haskell", (".hs",), ("haskell-language-server-wrapper", "--lsp")),
    ServerKind("ocaml", (".ml", ".mli"), ("ocamllsp",)),
    ServerKind("dart", (".dart",), ("dart", "language-server")),
    ServerKind("elixir", (".ex", ".exs"), ("elixir-ls",)),
    ServerKind("php", (".php",), ("phpactor", "language-server")),
)
"""The servers calu looks for by itself, one per language."""


def kind_for(path: str, configured: Mapping[str, Sequence[str]]) -> ServerKind | None:
    """Find the language server for a file.

    Args:
        path: The file's name or path.
        configured: `honesty.language_servers`: file ending (".rs") -> command line. An
            entry replaces the command of a known language, or names the server of a
            language `KNOWN` does not list. An empty command switches the language's server
            off.

    Returns:
        The server's description; None if no entry and no known language fits, or the entry
        that fits has an empty command. A configured entry is not looked for in the project
        (`project_bins` is empty): its command is used as written.
    """
    known = next((kind for kind in KNOWN if path.endswith(kind.suffixes)), None)
    for ending, command in configured.items():
        if not ending or not path.endswith(ending):
            continue
        if not command:
            return None
        if known is not None:
            return ServerKind(known.language, known.suffixes, tuple(command), (), known.ready_log)
        return ServerKind(ending.lstrip("."), (ending,), tuple(command))
    return known


def locate(kind: ServerKind, root: Path) -> tuple[tuple[str, ...], bool]:
    """Find the program of a language server for a project.

    Args:
        kind: The server.
        root: The project directory.

    Returns:
        (the command line with the program's path, True) if the program is a file in one of
        the project's own tool directories (`project_bins`); (the command line as it is,
        False) if the program is on the path; ((), False) if it is not installed.
    """
    for folder in kind.project_bins:
        program = root / folder / kind.command[0]
        if program.is_file():
            return (str(program), *kind.command[1:]), True
    if shutil.which(kind.command[0]) is not None:
        return kind.command, False
    return (), False
