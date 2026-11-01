"""Stream files as one uncompressed ("stored") zip whose exact length is known before the first byte.

Nothing is staged on disk. Each file gets a local header, its bytes in 512 KB chunks (CRC32 is
computed on the way) and a data descriptor; the central directory closes the archive. ZIP64 is
used only for files of 4 GiB or more, offsets past 4 GiB and archives with 65535+ entries.
"""
import os
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

CHUNK = 512 * 1024
LIMIT = 0xFFFFFFFF  # a 32-bit field holding this value means "see the ZIP64 extra field"
LOCAL_SIG, DESC_SIG, CENTRAL_SIG = 0x04034B50, 0x08074B50, 0x02014B50
END_SIG, END64_SIG, LOC64_SIG = 0x06054B50, 0x06064B50, 0x07064B50
FLAGS = 0x0808  # bit 3: sizes and CRC follow in a data descriptor; bit 11: names are UTF-8


class SourceChanged(Exception):
    """A file ended earlier than its announced size, so the promised length cannot be met."""


@dataclass
class Entry:
    """One file to put in the archive: its name inside the zip, where to read it and its size."""

    name: bytes
    path: Path
    size: int
    dos_time: int
    dos_date: int

    @property
    def zip64(self) -> bool:
        """Whether this file's sizes need 64 bits."""
        return self.size >= LIMIT


def dos_datetime(mtime: float) -> tuple[int, int]:
    """Convert a Unix time to the zip (time, date) pair; zip cannot store before 1980 or after 2107."""
    try:
        t = datetime.fromtimestamp(mtime)
    except (OverflowError, OSError, ValueError):
        t = datetime(1980, 1, 1)
    t = min(max(t, datetime(1980, 1, 1)), datetime(2107, 12, 31, 23, 59, 58))
    return (t.hour << 11 | t.minute << 5 | t.second // 2,
            (t.year - 1980) << 9 | t.month << 5 | t.day)


def make_entry(name: str, path: Path, size: int, mtime: float) -> Entry:
    """Build an entry; the name uses "/" and replaces anything that is not valid UTF-8."""
    return Entry(name.encode("utf-8", "replace"), path, size, *dos_datetime(mtime))


def collect(roots: list[tuple[str, Path]]) -> list[Entry]:
    """Walk each (name, file or folder) root and return its files sorted by name.

    Symlinks are skipped, so nothing outside a root can leak in. Raises OSError if a folder
    cannot be read; the caller decides what to tell the user.
    """
    entries: list[Entry] = []

    def walk(directory: Path, prefix: str) -> None:
        """Add the files below one folder, folders and files mixed in name order."""
        with os.scandir(directory) as it:
            found = sorted(it, key=lambda e: e.name.lower())
        for e in found:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                walk(Path(e.path), f"{prefix}/{e.name}")
            elif e.is_file(follow_symlinks=False):
                st = e.stat(follow_symlinks=False)
                entries.append(make_entry(f"{prefix}/{e.name}", Path(e.path), st.st_size, st.st_mtime))

    for name, path in roots:
        if path.is_dir():
            walk(path, name)
        else:
            st = path.stat()
            entries.append(make_entry(name, path, st.st_size, st.st_mtime))
    return entries


def local_header(e: Entry) -> bytes:
    """The header before a file's data; sizes are known, the CRC comes later in the descriptor."""
    extra = struct.pack("<HHQQ", 1, 16, e.size, e.size) if e.zip64 else b""
    size32 = LIMIT if e.zip64 else e.size
    return struct.pack("<IHHHHHIIIHH", LOCAL_SIG, 45 if e.zip64 else 20, FLAGS, 0, e.dos_time,
                       e.dos_date, 0, size32, size32, len(e.name), len(extra)) + e.name + extra


def descriptor(e: Entry, crc: int) -> bytes:
    """The record after a file's data that carries its CRC and sizes."""
    if e.zip64:
        return struct.pack("<IIQQ", DESC_SIG, crc, e.size, e.size)
    return struct.pack("<IIII", DESC_SIG, crc, e.size, e.size)


def central_entry(e: Entry, offset: int, crc: int) -> bytes:
    """The directory record of one file; its length does not depend on the CRC."""
    big_offset = offset >= LIMIT
    fields = ([e.size, e.size] if e.zip64 else []) + ([offset] if big_offset else [])
    extra = struct.pack(f"<HH{len(fields)}Q", 1, 8 * len(fields), *fields) if fields else b""
    size32 = LIMIT if e.zip64 else e.size
    return struct.pack("<IHHHHHHIIIHHHHHII", CENTRAL_SIG, 45 if fields else 20, 45 if fields else 20,
                       FLAGS, 0, e.dos_time, e.dos_date, crc, size32, size32, len(e.name), len(extra),
                       0, 0, 0, 0, LIMIT if big_offset else offset) + e.name + extra


def end_records(count: int, cd_offset: int, cd_size: int) -> bytes:
    """The end of the archive, with the ZIP64 records in front only when a 32-bit field is too small."""
    big = count >= 0xFFFF or cd_offset >= LIMIT or cd_size >= LIMIT
    out = b""
    if big:
        out = struct.pack("<IQHHIIQQQQ", END64_SIG, 44, 45, 45, 0, 0, count, count, cd_size, cd_offset)
        out += struct.pack("<IIQI", LOC64_SIG, 0, cd_offset + cd_size, 1)
    c16, o32, s32 = (0xFFFF, LIMIT, LIMIT) if big else (count, cd_offset, cd_size)
    return out + struct.pack("<IHHHHIIH", END_SIG, 0, 0, c16, c16, s32, o32, 0)


def total_length(entries: list[Entry]) -> int:
    """The exact number of bytes `stream` will produce, worked out without reading any data."""
    offset = cd_size = 0
    for e in entries:
        cd_size += len(central_entry(e, offset, 0))
        offset += len(local_header(e)) + e.size + len(descriptor(e, 0))
    return offset + cd_size + len(end_records(len(entries), offset, cd_size))


def stream(entries: list[Entry]) -> Iterator[bytes]:
    """Yield the archive piece by piece; raise SourceChanged if a file turns out shorter than announced."""
    done: list[tuple[Entry, int, int]] = []
    offset = 0
    for e in entries:
        header = local_header(e)
        yield header
        crc, left = 0, e.size
        # Read exactly the announced size: a file that grew is cut, one that shrank cannot be fixed.
        with open(e.path, "rb") as f:
            while left:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    raise SourceChanged(str(e.path))
                crc = zlib.crc32(chunk, crc)
                left -= len(chunk)
                yield chunk
        tail = descriptor(e, crc)
        yield tail
        done.append((e, offset, crc))
        offset += len(header) + e.size + len(tail)
    cd_size = 0
    for e, start, crc in done:
        record = central_entry(e, start, crc)
        cd_size += len(record)
        yield record
    yield end_records(len(done), offset, cd_size)
