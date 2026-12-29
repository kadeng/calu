# Rename of `claude_session_id` to `conversation_id` (Q38)

State: design of 2026-12-29, for review by calu2. The migration is built and tested on `feature/conversation-id`
(`0023_conversation_id.sql`, `tests/db/test_schema.py`); the code still uses the old name. The owner wants it before the release, and early, so that the
full round of tests runs on the final schema.

## Problem

`claude_session_id` holds the id of a conversation in every harness: Claude Code, Antigravity CLI and calu's own agent. The name is
wrong for two of the three. It is in the database, in the client protocol and in all clients. After the release, a rename
breaks installations of other people; now it breaks only the owner's.

`sessions.id` (`calu_session_id` in the protocol) is something else: one run of calu. One conversation can have several runs.

## What is renamed

| Layer | Old | New |
|---|---|---|
| Table `sessions`, table `session_requests` | column `claude_session_id` | `conversation_id` |
| Index | `sessions_claude_session` | `sessions_conversation` |
| SQL functions | parameters and result columns `claude_session_id`, `p_claude_session_id` | `conversation_id`, `p_conversation_id` |
| Protocol, requests and answers | `claude_session_id` | `conversation_id` |
| Python | `claude_session_id`, `set_claude_session`, `_record_claude_session` | `conversation_id`, `set_conversation`, `_record_conversation` |
| TypeScript, Kotlin | `claudeSessionId` | `conversationId` |

Not renamed: the files of the migrations 0001 to 0022, records and notes of the past, recorded runs of other programs, and names inside
the adapter of Claude Code (`src/calu/harness/adapters/claude/`) where they mean Claude Code's own session id.

## The migration (0023)

    ALTER TABLE ... RENAME COLUMN     on both tables; constraints and column grants follow by themselves
    ALTER INDEX ... RENAME
    DROP FUNCTION + CREATE FUNCTION   for every function that names the column or the parameter
    REVOKE + GRANT                    again for each of them, as DROP removes the grants

- The body of an SQL or PL/pgSQL function is kept as text. The rename of a column does not reach it, and the function fails at its next call. So the
  list of functions has to come from the catalog (`pg_proc.prosrc`), not from a search in the files.
- `CREATE OR REPLACE FUNCTION` cannot change the name of a parameter; hence the `DROP`.
- In a function whose parameter has the name of the column, the parameter stays qualified with the function's name, as now.
- By the migration files, five functions name the column. Four get a `DROP` and `CREATE`, because a parameter or a result column is renamed:
  `calu_conversation_sessions`, `calu_fork_point`, `calu_recent_sessions` and `calu_relay_session_request` (its newest form is in 0016).
  0016 left the older form of the last one, with eleven parameters, in the database. Nothing calls it, and 0023 drops it.
- `calu_same_conversation(other uuid)` uses the column in its body only. It gets `CREATE OR REPLACE`: the policies `session_reads` on
  `chat_summaries`, `sessions`, `steps` and `turns` depend on it, so a `DROP` would fail.

## Old and new programs together

| Case | What happens |
|---|---|
| New calu, database not migrated | every query of the column fails. calu has to say "run `calu db migrate`" before that, not after |
| Old calu, database migrated | its queries fail. Running sessions have to end before the migration |
| New calu, old client (VSCode extension, app 0.5.1) | `PROTOCOL_VERSION` becomes 2, and the VSCode extension already warns about a difference |

Proposal: a clean cut, without the old name beside the new one. There are no users besides the owner yet, and a second name would stay for good.

## Tests

1. Migrate a database that stands at 0022 and has rows in both tables. The values are the same afterwards.
2. After the migration no function in `pg_proc` contains the old name.
3. The grants of the recreated functions and of the column are the same before and after, read from the catalog.
4. Each recreated function is called once as the role that uses it.
5. A search over the source finds the old name only in the places listed as "not renamed".
6. An old client against the new server, over the real protocol: a client that sends `claude_session_id` in `ide.start` gets an error that tells it to
   update. It must not start a new conversation in place of the one it asked for. (A client does not name its own version.)
7. The recorded runs (`test-scenarios/harness/runs`) are recorded anew or changed by a script, and the difference is the name only.

## Order

1. Migration and Python with the protocol, generated TypeScript included. 2. VSCode extension and pane. 3. Kotlin: shared module, PyCharm plugin,
Android app (new version). 4. Documents. All on one branch; it reaches `main` as a whole, because the parts do not work apart.

## Questions for the reviewer

1. Clean cut, or accept the old name in requests for one version?
2. Is the old name stored inside JSON values in the database (events, payloads, settings), where the rename of a column does not reach it?
   Found so far: the audit log keeps whole rows, but only of `checker_types`, `config` and `rules`, which do not have the column.
3. Do row level security policies, triggers or views use the column, besides the functions?
   Found so far: no policy names it. Four policies reach it through `calu_same_conversation`; see "The migration".
4. Does the app say anything when the protocol version differs, or does it fail silently?
