'''
packaging/windows/icon.py
Author: maymeridian
Description: Draws Echo.ico: the four sound bars of the page's logo, white on an orange tile.
             - Each size is drawn for itself, 8 times as large and averaged down, and stored as
               a PNG inside the .ico.
             - `python packaging/windows/icon.py <file>` writes the icon alone, to look at it.
'''

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import numpy as np

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)  # px: what Windows asks for at 100% to 400%
OVERSAMPLE = 8  # each pixel is the average of this many squared
GRID = 16  # units across the logo, as in index.html
TILE = (0xD0, 0x44, 0x0E)  # --accent in style.css
BAR = (0xFF, 0xFF, 0xFF)
TILE_RADIUS = 3.5  # units
# The bars as (x, y, width, height) in units: the logo's, with its margins a little wider so
# they sit inside the tile.
BARS = ((2.6, 6.4, 1.8, 3.2), (5.6, 4.2, 1.8, 7.6), (8.6, 2.8, 1.8, 10.4), (11.6, 5.6, 1.8, 4.8))


def rounded(x, y, box, radius):
    """Which points are inside the box (x, y, width, height) with corners of this radius."""
    left, top, width, height = box
    dx = np.abs(x - left - width / 2) - (width / 2 - radius)
    dy = np.abs(y - top - height / 2) - (height / 2 - radius)
    outside = np.hypot(np.maximum(dx, 0), np.maximum(dy, 0))
    return outside + np.minimum(np.maximum(dx, dy), 0) <= radius


def draw(size: int) -> np.ndarray:
    """The icon at this size, as (size, size, 4) bytes of RGBA."""
    # 1. The centre of every small square, in units
    n = size * OVERSAMPLE
    at = (np.arange(n) + 0.5) * GRID / n
    x, y = np.meshgrid(at, at)
    # 2. The tile, then the bars over it
    tile = rounded(x, y, (0, 0, GRID, GRID), TILE_RADIUS)
    bars = np.zeros_like(tile)
    for box in BARS:
        bars |= rounded(x, y, box, box[2] / 2)
    colour = np.where(bars[..., None], BAR, TILE) * tile[..., None]
    # 3. Averaged down. The colour is averaged over the covered part only, so the tile's edge
    #    isn't darkened.
    shape = (size, OVERSAMPLE, size, OVERSAMPLE)
    cover = tile.reshape(shape).mean(axis=(1, 3))
    mean = colour.reshape(*shape, 3).mean(axis=(1, 3)) / np.maximum(cover, 1e-9)[..., None]
    return np.dstack([mean, cover * 255]).round().astype(np.uint8)


def png(pixels: np.ndarray) -> bytes:
    """The RGBA pixels as a PNG file."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One of the file's parts: its length, kind, data and checksum."""
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    height, width = pixels.shape[:2]
    rows = b"".join(b"\0" + row.tobytes() for row in pixels)  # filter 0: as they are
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8-bit RGBA
    parts = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + parts


def write_icon(path: Path) -> None:
    """Writes the icon, in every size, to `path`."""
    images = [png(draw(size)) for size in SIZES]
    offset = 6 + 16 * len(images)  # the header, then an entry for each image
    entries = []
    for size, image in zip(SIZES, images):
        side = size % 256  # 256 is written as 0
        entries.append(struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(image), offset))
        offset += len(image)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + b"".join(entries + images))


if __name__ == "__main__":
    write_icon(Path(sys.argv[1]))
