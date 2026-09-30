#!/usr/bin/env python3
"""Rasterize MyFund's existing simple SVG mark to the PNG required by Linux packages."""

from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SVG_PATH = ROOT.parent / "myfund-web" / "public" / "favicon.svg"
OUTPUT_PATH = ROOT / "resources" / "icon.png"
SIZE = 512
SUPERSAMPLE = 2


def num(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    match = re.match(r"^\s*(-?(?:\d+(?:\.\d*)?|\.\d+))", value)
    return float(match.group(1)) if match else default


def rounded_rect_contains(px: float, py: float, rect: dict[str, float]) -> bool:
    x, y, w, h = rect["x"], rect["y"], rect["width"], rect["height"]
    if not (x <= px <= x + w and y <= py <= y + h):
        return False
    rx = min(rect["rx"], w / 2)
    ry = min(rect["ry"], h / 2)
    if rx <= 0 or ry <= 0:
        return True
    cx = min(max(px, x + rx), x + w - rx)
    cy = min(max(py, y + ry), y + h - ry)
    return ((px - cx) / rx) ** 2 + ((py - cy) / ry) ** 2 <= 1


def png_chunk(kind: bytes, data: bytes) -> bytes:
    payload = kind + data
    return struct.pack(">I", len(data)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def main() -> None:
    root = ET.parse(SVG_PATH).getroot()
    view_box = [float(part) for part in root.attrib.get("viewBox", "0 0 32 32").split()]
    vx, vy, vw, vh = view_box
    shapes: list[tuple[dict[str, float], tuple[int, int, int, int]]] = []
    for node in root:
        if not node.tag.endswith("rect"):
            continue
        fill = node.attrib.get("fill", "#000000")
        color_hex = fill.lstrip("#")
        color = tuple(bytes.fromhex(color_hex)) if len(color_hex) == 6 else (0, 0, 0)
        rect = {
            "x": num(node.attrib.get("x")),
            "y": num(node.attrib.get("y")),
            "width": num(node.attrib.get("width")),
            "height": num(node.attrib.get("height")),
            "rx": num(node.attrib.get("rx")),
            "ry": num(node.attrib.get("ry"), num(node.attrib.get("rx"))),
        }
        shapes.append((rect, (*color, 255)))

    high = SIZE * SUPERSAMPLE
    pixels = bytearray(high * high * 4)
    for py in range(high):
        svg_y = vy + (py + 0.5) * vh / high
        for px in range(high):
            svg_x = vx + (px + 0.5) * vw / high
            color = (0, 0, 0, 0)
            for rect, fill in shapes:
                if rounded_rect_contains(svg_x, svg_y, rect):
                    color = fill
            offset = (py * high + px) * 4
            pixels[offset : offset + 4] = bytes(color)

    raw = bytearray()
    for y in range(SIZE):
        raw.append(0)  # PNG filter: None
        for x in range(SIZE):
            offsets = [((y * SUPERSAMPLE + sy) * high + (x * SUPERSAMPLE + sx)) * 4
                       for sy in range(SUPERSAMPLE) for sx in range(SUPERSAMPLE)]
            for channel in range(4):
                raw.append(sum(pixels[offset + channel] for offset in offsets) // len(offsets))

    header = struct.pack(">2I5B", SIZE, SIZE, 8, 6, 0, 0, 0)
    image = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header)
    image += png_chunk(b"IDAT", zlib.compress(bytes(raw), level=9)) + png_chunk(b"IEND", b"")
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_bytes(image)
    print(f"Rendered {SVG_PATH.relative_to(ROOT.parent)} -> {OUTPUT_PATH.relative_to(ROOT)} ({SIZE}x{SIZE})")


if __name__ == "__main__":
    main()
