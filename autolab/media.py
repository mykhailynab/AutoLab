"""Width and height of a PNG image or an MP4 video, read from its header, so that the page can reserve the right space before it loads."""

import functools
import os
import struct


def _mp4(f, a, b):
    """Look for the first video track's header (``tkhd``) in the boxes between the offsets ``a`` and ``b``."""
    while a + 8 <= b:
        f.seek(a)
        n, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if n == 1:
            n, head = struct.unpack(">Q", f.read(8))[0], 16
        elif n == 0:
            n = b - a
        if n < head:
            return None
        if kind in (b"moov", b"trak"):
            found = _mp4(f, a + head, a + n)
            if found:
                return found
        elif kind == b"tkhd":
            f.seek(a + n - 8)
            w, h = struct.unpack(">II", f.read(8))
            if w and h:
                return w >> 16, h >> 16
        a += n
    return None


@functools.lru_cache(maxsize=4096)
def _size(path, mtime):
    try:
        with open(path, "rb") as f:
            if path.endswith(".mp4"):
                return _mp4(f, 0, os.path.getsize(path))
            start = f.read(24)
            return struct.unpack(">II", start[16:24]) if start[:8] == b"\x89PNG\r\n\x1a\n" else None
    except (OSError, struct.error):
        return None


def size(path, mtime):
    """(width, height), or None if unknown. ``mtime`` makes a rewritten file be read again."""
    return _size(path, mtime) if path.endswith((".png", ".mp4")) else None
