import io
import os
import struct
import zipfile

import pytest

from hoard import zipstream


def build(tmp_path, files):
    """Write {name: bytes} below tmp_path and return the collected entries of that folder."""
    for name, data in files.items():
        p = tmp_path / "root" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return zipstream.collect([("root", tmp_path / "root")])


def test_round_trip_is_a_valid_zip_with_exact_length(tmp_path):
    files = {"a.txt": b"hello", "sub/b.bin": os.urandom(1_300_000), "sub/ü ö.txt": b"unicode",
             "empty": b""}
    entries = build(tmp_path, files)
    data = b"".join(zipstream.stream(entries))
    assert len(data) == zipstream.total_length(entries)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None  # every CRC matches
        assert sorted(z.namelist()) == sorted(f"root/{n}" for n in files)
        for n, content in files.items():
            assert z.read(f"root/{n}") == content
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())


def test_single_file_root_and_dos_time_clamp(tmp_path):
    f = tmp_path / "old.txt"
    f.write_bytes(b"x")
    os.utime(f, (0, 0))  # 1970 cannot be stored in a zip
    entries = zipstream.collect([("old.txt", f)])
    with zipfile.ZipFile(io.BytesIO(b"".join(zipstream.stream(entries)))) as z:
        assert z.getinfo("old.txt").date_time[0] >= 1980


def test_symlinks_are_skipped(tmp_path):
    entries = build(tmp_path, {"real.txt": b"r"})
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    try:
        os.symlink(outside, tmp_path / "root" / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available here")
    entries = zipstream.collect([("root", tmp_path / "root")])
    assert [e.name for e in entries] == [b"root/real.txt"]


def test_file_that_shrinks_while_streaming_raises(tmp_path):
    entries = build(tmp_path, {"a.txt": b"0123456789"})
    entries[0].path.write_bytes(b"01")
    with pytest.raises(zipstream.SourceChanged):
        b"".join(zipstream.stream(entries))


def test_file_that_grows_is_cut_at_the_announced_size(tmp_path):
    entries = build(tmp_path, {"a.txt": b"0123"})
    entries[0].path.write_bytes(b"0123456789")
    data = b"".join(zipstream.stream(entries))
    assert len(data) == zipstream.total_length(entries)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.read("root/a.txt") == b"0123" and z.testzip() is None


def test_more_than_65534_entries_uses_zip64_end_records(tmp_path):
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    entries = [zipstream.make_entry(f"f{i}", empty, 0, 1_700_000_000) for i in range(70_000)]
    data = b"".join(zipstream.stream(entries))
    assert len(data) == zipstream.total_length(entries)
    assert struct.pack("<I", zipstream.END64_SIG) in data[-200:]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert len(z.namelist()) == 70_000


def test_a_file_of_4_gib_gets_zip64_sizes_without_reading_it(tmp_path):
    big = zipstream.make_entry("big.iso", tmp_path / "unused", 5 << 30, 1_700_000_000)
    small = zipstream.make_entry("a.txt", tmp_path / "unused", 3, 1_700_000_000)
    assert big.zip64 and not small.zip64
    head = zipstream.local_header(big)
    assert struct.unpack_from("<I", head, 18)[0] == 0xFFFFFFFF  # compressed size placeholder
    assert struct.unpack_from("<HHQQ", head, 30 + len(big.name)) == (1, 16, 5 << 30, 5 << 30)
    assert len(zipstream.descriptor(big, 7)) == 24 and len(zipstream.descriptor(small, 7)) == 16
    assert zipstream.total_length([big, small]) > 5 << 30


def test_offset_past_4_gib_goes_into_the_central_extra_field(tmp_path):
    e = zipstream.make_entry("a.txt", tmp_path / "unused", 3, 1_700_000_000)
    record = zipstream.central_entry(e, 6 << 30, 0)
    assert struct.unpack_from("<I", record, 42)[0] == 0xFFFFFFFF
    assert struct.unpack_from("<HHQ", record, 46 + len(e.name)) == (1, 8, 6 << 30)
    assert len(zipstream.central_entry(e, 10, 0)) == len(record) - 12
