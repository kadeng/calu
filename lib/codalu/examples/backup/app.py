"""An example client of the local storage module. Importing it writes no files."""

from pathlib import Path

from storage import save as persist


def backup(destination: Path, data: bytes) -> None:
    """Write a local copy of the data without sending it to a server.

    Args:
        destination: File to create or overwrite in an existing directory.
        data: Complete contents of the backup.

    Raises:
        OSError: Saving the backup failed. A partial file may remain.
    """
    persist(destination, data)
