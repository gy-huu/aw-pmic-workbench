"""Draw the AW PMIC app icon as four antialiased RGBA PNGs in a Windows ICO."""

import argparse
from math import ceil, sqrt
from pathlib import Path
from struct import pack
import zlib


SIZES = (16, 32, 48, 256)


def chunk(kind, data):
    return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))


def png(size):
    # Draw on a 64-unit grid. Round edges at sample centres, then average
    # premultiplied colours, so translucent edges stay clean on either theme.
    samples = 8 if size < 256 else 4
    side = size * samples
    scale = side / 64
    rows = [[None] * side for _ in range(side)]

    def edge(value):
        return ceil(value * scale - 0.5)

    def box(x0, y0, x1, y1, radius, top, bottom=None):
        start = bytes.fromhex(top)
        end = bytes.fromhex(bottom or top)
        for j in range(edge(y0), edge(y1)):
            y = (j + 0.5) / scale
            dy = max(0, y0 + radius - y, y - y1 + radius)
            inset = radius - sqrt(max(0, radius**2 - dy**2))
            left, right = edge(x0 + inset), edge(x1 - inset)
            t = (y - y0) / (y1 - y0)
            color = tuple(round(a + (b - a) * t) for a, b in zip(start, end))
            rows[j][left:right] = [color] * (right - left)

    small = size == 16
    pins = (14, 26, 38, 50) if small else (14, 23, 32, 41, 50)
    half = 2 if small else 2.5
    for x in pins:
        for lo, hi in ((1, 12), (52, 63)):
            box(x - half, lo, x + half, hi, 1.3, "FFDC73", "CA8215")
            box(lo, x - half, hi, x + half, 1.3, "FFDC73", "CA8215")
            box(x - half, lo + 1, x + half, hi - 1, 1, "F0B429")
            box(lo + 1, x - half + 1, hi - 1, x + half - 1, 1, "F0B429")

    box(8, 8, 56, 56, 9, "247E6C", "062C30")
    box(9, 9, 55, 54.5, 8, "146356", "0F3D3E")
    if not small:
        box(14, 14, 18, 18, 2, "F0B429")  # pin 1

    # A half pixel on the 16 px frame keeps the vertical edges aligned.
    centre = 34 if small else 32
    radius = 2.25 if small else 2
    trace = [(14, 38), (22, 38), (22, 26), (centre, 26),
             (centre, 38), (42, 38), (42, 26), (50, 26)]
    for (x, y), (u, v) in zip(trace, trace[1:]):
        box(min(x, u) - radius, min(y, v) - radius,
            max(x, u) + radius, max(y, v) + radius, radius, "CAFFED")

    data = bytearray()
    for y in range(0, side, samples):
        data.append(0)  # PNG filter None
        for x in range(0, side, samples):
            pixels = [p for row in rows[y:y + samples] for p in row[x:x + samples] if p]
            count = len(pixels)
            if count:
                data.extend(round(sum(c) / count) for c in zip(*pixels))
                data.append(round(255 * count / samples**2))
            else:
                data.extend(bytes(4))
    header = pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(data, 9)) + chunk(b"IEND", b""))


def build_ico_bytes() -> bytes:
    directory = bytearray(pack("<HHH", 0, 1, len(SIZES)))
    frames = bytearray()
    offset = 6 + 16 * len(SIZES)
    for size in SIZES:
        frame = png(size)
        # The ICO directory represents 256 with a zero width/height byte.
        directory.extend(pack("<BBBBHHII", size % 256, size % 256, 0, 0,
                              1, 32, len(frame), offset + len(frames)))
        frames.extend(frame)
    return bytes(directory + frames)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.parse_args().out.write_bytes(build_ico_bytes())
