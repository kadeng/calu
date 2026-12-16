"""Local file storage for the Codalu caller lookup example."""

from pathlib import Path


def save(destination: Path, data: bytes) -> None:
    """Write a file on this machine, replacing any previous contents.

    Args:
        destination: File to create or overwrite. Its parent directory must exist.
        data: Bytes to store without conversion.

    Raises:
        OSError: Opening or writing the file failed. A partial file may remain.
    """
    destination.write_bytes(data)
