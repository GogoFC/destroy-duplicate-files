"""Full-content hashing with a fixed-size read buffer."""

import hashlib
from collections.abc import Callable
from typing import BinaryIO, Protocol

ALGORITHMS = ("blake3", "sha256")
_CHUNK_SIZE = 1024 * 1024
_SAMPLE_SIZE = 32 * 1024


class Hasher(Protocol):
    def update(self, data: bytes, /) -> object: ...

    def hexdigest(self) -> str: ...


HasherFactory = Callable[[], Hasher]


def hasher_for(algorithm: str) -> HasherFactory:
    if algorithm == "sha256":
        return hashlib.sha256
    if algorithm == "blake3":
        try:
            from blake3 import blake3
        except ModuleNotFoundError as exc:
            if exc.name != "blake3":
                raise
            raise ValueError(
                "BLAKE3 requires the blake3 package. Install the project or use --algorithm sha256."
            ) from exc
        return blake3
    raise ValueError(f"Unsupported hash algorithm {algorithm!r}")


def digest_stream(
    stream: BinaryIO, size: int, new_hasher: HasherFactory,
    check_cancelled: Callable[[], None] | None = None,
    on_chunk: Callable[[int], None] | None = None,
) -> str:
    hasher = new_hasher()
    remaining = size
    while remaining:
        if check_cancelled is not None:
            check_cancelled()
        chunk = stream.read(min(_CHUNK_SIZE, remaining))
        if not chunk:
            raise OSError("file ended before its recorded size")
        hasher.update(chunk)
        remaining -= len(chunk)
        if on_chunk is not None:
            on_chunk(len(chunk))
    if stream.read(1):
        raise OSError("file contains data beyond its recorded size")
    return hasher.hexdigest()


def sample_digest(stream: BinaryIO, size: int, new_hasher: HasherFactory) -> str:
    """Fingerprint the start and end of a large file to eliminate unequal candidates."""
    hasher = new_hasher()
    for offset in (0, size - _SAMPLE_SIZE):
        stream.seek(offset)
        sample = stream.read(_SAMPLE_SIZE)
        if len(sample) != _SAMPLE_SIZE:
            raise OSError("file ended before its recorded size")
        hasher.update(sample)
    return hasher.hexdigest()
