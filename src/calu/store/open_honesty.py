"""What a checkout still has to settle in code honesty, kept between sessions (migration 0020).

    an open mark            a spot found dishonest that no edit or review has settled
    a unit to judge again   code that uses a unit whose contract changed

A session holds both in its honesty state (`calu.honesty.HonestyState`). It stores them here
whenever they change, and the next session in the same checkout takes them over before it looks
at the state for the first time. Without that a restart forgot what was found about files that
did not change themselves: the state was clean, and the next commit was certified.

The rows belong to a **checkout** (host name and root directory) and not to a file's content. The
same caller is honest in another checkout where the function it calls did not change.

Two sessions can work in one checkout. So a session adds and removes single rows and never
replaces the whole list.
"""

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from calu.db import Db


@dataclass(frozen=True)
class OpenItem:
    """One open mark, or with `cause` one unit to judge again.

    Paths count from the checkout's root. A file outside it has its absolute path.
    """

    path: str
    symbol: str = ""
    """The dotted name in the file; "" for the whole file, or for its top level."""
    reason: str = ""
    """A mark's reason."""
    opened_by: str | None = None
    """Who opened a mark (`HonestyMark.opened_by`)."""
    opened_at: str = ""
    """When a mark was opened, in ISO form."""
    cause: str = ""
    """For a unit to judge again: the changed unit, "path:dotted.name". "" for a mark."""
    before: str = ""
    """The contract of `cause` that the unit was judged against."""
    after: str = ""
    """The contract of `cause` when the item was stored."""
    cause_content: str = ""
    """The SHA-256 of the content that `after` was read from; "" if not known."""


def _as_json(item: OpenItem) -> str:
    """Write an item for its column. PostgreSQL holds no NUL character, so each becomes ␀.

    Args:
        item: The item.

    Returns:
        A JSON object with the item's fields.
    """
    return json.dumps(
        {name: value and value.replace("\x00", "␀") for name, value in vars(item).items()}
    )


async def load(db: Db, checkout: str) -> dict[int, OpenItem]:
    """Read what a checkout still has to settle.

    Args:
        db: A connection that may read `open_honesty`.
        checkout: "<host name>:<root directory>".

    Returns:
        Row id -> item, in the order the items were stored.

    Raises:
        TypeError: If a row holds a field this version does not know.
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT id, item FROM open_honesty WHERE checkout = %s ORDER BY id", (checkout,)
    )
    return {int(row[0]): OpenItem(**row[1]) for row in rows}


async def change(
    db: Db,
    checkout: str,
    added: Sequence[OpenItem],
    settled: Collection[int],
    session_id: str | None = None,
) -> list[int]:
    """Store new items of a checkout and delete the settled ones, in one statement.

    Args:
        db: A connection that may change `open_honesty`.
        checkout: "<host name>:<root directory>".
        added: The items to store.
        settled: The ids of the rows to delete; one that is gone already is ignored.
        session_id: The session that stores them, for the record.

    Returns:
        The row ids of `added`, in their order.

    Raises:
        psycopg.Error: On database errors.
    """
    # The two parts of the statement do not depend on each other: a data-modifying WITH part
    # runs whether or not the main part reads it.
    rows = await db.all(
        "WITH gone AS (DELETE FROM open_honesty WHERE checkout = %s AND id = ANY(%s))"
        " INSERT INTO open_honesty (checkout, item, session_id)"
        " SELECT %s, new.item, %s::uuid FROM unnest(%s::jsonb[]) WITH ORDINALITY AS new (item, n)"
        " ORDER BY new.n RETURNING id",
        (
            checkout,
            list(settled),
            checkout,
            session_id,
            [_as_json(item) for item in added],
        ),
    )
    return sorted(int(row[0]) for row in rows)


async def clear_checkout(db: Db, checkout: str) -> int:
    """Delete every stored open mark and unit to judge again of a checkout.

    For `calu honesty trust` when a person certifies the HEAD of a clean git checkout.

    Args:
        db: A connection that may change `open_honesty`.
        checkout: "<host name>:<root directory>".

    Returns:
        How many rows were deleted.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all("DELETE FROM open_honesty WHERE checkout = %s RETURNING id", (checkout,))
    return len(rows)
