"""CRC-32 checksums with a lookup table."""

from tables import TABLE


def crc32(data: bytes) -> int:
    """Return the CRC-32 of `data`, as `zlib.crc32` does."""
    value = 0xFFFFFFFF
    for byte in data:
        value = (value >> 8) ^ TABLE[(value ^ byte) & 0xFF][0]
    return value ^ 0xFFFFFFFF
