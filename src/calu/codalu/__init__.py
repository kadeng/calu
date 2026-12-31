"""codalu as calu's source of the code that uses a changed unit.

codalu (`lib/codalu`) is a worker program, `codalu serve`. It parses Python, TypeScript,
JavaScript, Rust, Kotlin, Java, C#, C, C++ and CUDA itself and says, for a changed function, method
or class, which places of a checkout use it. calu starts one worker per checkout and asks it over
JSON-RPC. The design of the integration is `lib/codalu/CALU_INTEGRATION_DESIGN.md`.

The modules, from the process outwards:

- `worker`: one `codalu serve` process and one request to it at a time.
- `binary`: where the program is, and whether it speaks the protocol calu was built for.
- `scope`: which files of a checkout codalu reads and reports on, and its import roots.
- `oracle`: which type checkers codalu may ask, and where they find a project's code.
- `service`: the worker of one checkout, shared by the sessions of a process. It restarts
  a worker that failed and never passes a failure off as an answer.
- `views`: the two states of a checkout a session compares, the one judged last and the
  present one.
- `lookups`: single questions about a view or a text, answered in calu's terms.
- `edits`: what an edit does to the units of its file.
- `moves`: what differs between two views, and which units only moved.
- `sweep`: a model call that sorts the places codalu could not decide.

A failure of codalu is never an empty answer. A request that got no reply raises
`CodaluLost`, and a request the worker refused raises `CodaluRefused`. The caller then
finds the users of a changed unit with the word search (`calu.refindex.search`).
"""

from calu.codalu.worker import CodaluError, CodaluLost, CodaluRefused

__all__ = ["CodaluError", "CodaluLost", "CodaluRefused"]
