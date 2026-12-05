#!/usr/bin/env python3
"""Render the placeholder image served by the generate_image stub tool.

Pure standard library: builds an RGB PNG by hand (zlib + CRC chunks), so the
repo carries a small deterministic stub without any image toolchain. Run it to
regenerate proxy/img/stub.png.
"""
import struct
import sys
import zlib

WIDTH = 512
HEIGHT = 512
BG = (38, 42, 52)
STRIPE_A = (58, 64, 78)
STRIPE_B = (74, 82, 100)
BORDER = (198, 74, 74)
MARK = (232, 232, 236)
BORDER_WIDTH = 10
STRIPE_WIDTH = 24


def pixel(x, y):
    """Color of one pixel: border, diagonal stripes and a center mark."""
    if x < BORDER_WIDTH or y < BORDER_WIDTH or \
            x >= WIDTH - BORDER_WIDTH or y >= HEIGHT - BORDER_WIDTH:
        return BORDER
    if ((x + y) // STRIPE_WIDTH) % 2 == 0:
        return STRIPE_A
    return STRIPE_B


def center_mark(x, y):
    """A simple square glyph in the middle, drawn over the stripes."""
    cx, cy = WIDTH // 2, HEIGHT // 2
    half = 60
    bar = 14
    inside = (abs(x - cx) <= half and abs(y - cy) <= half)
    hollow = (abs(x - cx) <= half - bar and abs(y - cy) <= half - bar)
    return inside and not hollow


def build_png():
    """Encode WIDTH x HEIGHT RGB pixels as a PNG byte string."""
    raw = bytearray()
    for y in range(HEIGHT):
        raw.append(0)  # filter type: none
        for x in range(WIDTH):
            color = MARK if center_mark(x, y) else pixel(x, y)
            raw += bytes(color)

    def chunk(tag, payload):
        block = tag + payload
        return (struct.pack(">I", len(payload)) + block +
                struct.pack(">I", zlib.crc32(block) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 9)) +
            chunk(b"IEND", b""))


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else "proxy/img/stub.png"
    data = build_png()
    with open(target, "wb") as handle:
        handle.write(data)
    print("wrote %s (%d bytes)" % (target, len(data)))


if __name__ == "__main__":
    main()