"""Making an AVIF container smaller without touching a single coded pixel.

Some AVIFs carry padding — `free` and `skip` boxes — that a decoder ignores
entirely. Dropping them is pure size at exactly zero cost to the image, which
matters more than its size suggests: where a rival passed a file through
unchanged, its quality is 100 and cannot be beaten, so a strictly smaller file
that decodes to the identical image is the best result available.

Removing a box that sits before `mdat` moves the coded data earlier, so the
item locations have to be corrected by the same amount. Every result is
verified by decoding it and comparing against the original, and discarded if it
does not match, so a mistake here can cost time but not correctness.
"""

from __future__ import annotations

import struct

CONTAINERS = {b"meta", b"iprp", b"ipco", b"iinf", b"moov", b"trak", b"mdia"}
PADDING = {b"free", b"skip"}


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    """Walk one level of the box tree: (offset, header_len, size, kind)."""
    end = len(data) if end is None else end
    i = start
    while i + 8 <= end:
        size = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        header = 8
        if size == 1:
            if i + 16 > end:
                return
            size = int.from_bytes(data[i + 8 : i + 16], "big")
            header = 16
        elif size == 0:
            size = end - i
        if size < header or i + size > end:
            return
        yield i, header, size, kind
        i += size


def _find(data: bytes, path: tuple[bytes, ...]) -> tuple[int, int, int] | None:
    """Locate a nested box by its path, returning (offset, header, size)."""
    start, end = 0, len(data)
    found = None
    for depth, want in enumerate(path):
        found = None
        for off, header, size, kind in _boxes(data, start, end):
            if kind == want:
                found = (off, header, size)
                break
        if found is None:
            return None
        off, header, size = found
        # `meta` and `iinf` are full boxes: four bytes of version and flags sit
        # between the header and the first child.
        skip = 4 if want in (b"meta", b"iinf") else 0
        start, end = off + header + skip, off + size
    return found


def _shift_iloc(data: bytearray, iloc_at: int, header: int, size: int,
                delta: int) -> bool:
    """Subtract `delta` from every absolute item offset in an `iloc` box."""
    p = iloc_at + header
    version = data[p]
    p += 4  # version and flags
    packed = data[p]
    offset_size, length_size = packed >> 4, packed & 15
    packed = data[p + 1]
    base_offset_size, index_size = packed >> 4, packed & 15
    p += 2
    if version < 2:
        count = struct.unpack(">H", data[p : p + 2])[0]
        p += 2
    else:
        count = struct.unpack(">I", data[p : p + 4])[0]
        p += 4

    def read(at: int, width: int) -> int:
        return int.from_bytes(data[at : at + width], "big") if width else 0

    def write(at: int, width: int, value: int) -> None:
        if width:
            data[at : at + width] = value.to_bytes(width, "big")

    end = iloc_at + size
    for _ in range(count):
        if p + 2 > end:
            return False
        p += 2 if version < 2 else 4          # item_ID
        construction = 0
        if version in (1, 2):
            construction = data[p + 1] & 15
            p += 2
        p += 2                                 # data_reference_index
        base_at, base = p, read(p, base_offset_size)
        p += base_offset_size
        extents = struct.unpack(">H", data[p : p + 2])[0]
        p += 2
        # construction_method 1 means the data is inside the `idat` box and the
        # offsets are relative to it, so moving `mdat` does not affect them.
        if construction == 0 and base_offset_size and base:
            write(base_at, base_offset_size, base - delta)
        for _ in range(extents):
            if version in (1, 2) and index_size:
                p += index_size
            if construction == 0 and not base:
                write(p, offset_size, read(p, offset_size) - delta)
            p += offset_size + length_size
    return True


def unpad(data: bytes) -> bytes | None:
    """Return the file with padding boxes removed, or None if we cannot.

    The caller is expected to verify the result decodes identically; this
    function is deliberately willing to give up rather than guess.
    """
    top = list(_boxes(data))
    if not top:
        return None
    padding = [(off, size) for off, _h, size, kind in top if kind in PADDING]
    if not padding:
        return None
    mdat = next((off for off, _h, _s, kind in top if kind == b"mdat"), None)
    if mdat is None:
        return None

    removed_before = sum(size for off, size in padding if off < mdat)
    out = bytearray()
    drop = {off for off, _ in padding}
    for off, _h, size, _kind in top:
        if off not in drop:
            out += data[off : off + size]

    if removed_before:
        iloc = _find(bytes(out), (b"meta", b"iloc"))
        if iloc is None:
            return None
        if not _shift_iloc(out, iloc[0], iloc[1], iloc[2], removed_before):
            return None
    return bytes(out)
