"""生成应用图标（纯标准库，不依赖 Pillow）。

图案：蓝紫渐变圆角方块 + 白色进度环，呼应「专注计时 / 学习进度」。
产出：
  icons/32x32.png
  icons/128x128.png
  icons/icon.ico   （内含 16/32/48/256 四帧，Vista+ 用 PNG 压缩帧）

用法：python scripts/make-icons.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

# 与 tokens.css 的主色一致：Action Blue → Sky Blue
START = (0x00, 0x66, 0xCC)
END = (0x29, 0x97, 0xFF)


def _lerp(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def _inside_rounded(x: float, y: float, size: float, radius: float) -> bool:
    if x < 0 or y < 0 or x > size or y > size:
        return False
    # 四个角做圆角裁剪
    cx = min(max(x, radius), size - radius)
    cy = min(max(y, radius), size - radius)
    dx = x - cx
    dy = y - cy
    return dx * dx + dy * dy <= radius * radius


def _angle_deg(dx: float, dy: float) -> float:
    """返回 [0,360) 的屏幕坐标角度，0 = 右，顺时针增大。"""
    return (math.degrees(math.atan2(dy, dx)) + 360.0) % 360.0


def render(size: int) -> bytes:
    """生成 size×size 的 RGBA 像素行（含 filter 字节），返回 PNG 的 IDAT 原始数据。"""
    rows: list[bytes] = []
    radius = size * 0.23
    cx = cy = (size - 1) / 2.0
    ring_radius = size * 0.285
    ring_width = size * 0.088
    head_radius = size * 0.078

    for y in range(size):
        row = bytearray()
        row.append(0)  # filter type 0
        for x in range(size):
            fx = x + 0.5
            fy = y + 0.5
            if not _inside_rounded(fx, fy, size, radius):
                row.extend((0, 0, 0, 0))
                continue

            t = (fx + fy) / (2.0 * size)
            red = _lerp(START[0], END[0], t)
            green = _lerp(START[1], END[1], t)
            blue = _lerp(START[2], END[2], t)

            dx = fx - cx
            dy = fy - cy
            distance = math.hypot(dx, dy)
            angle = _angle_deg(dx, dy)

            on_ring = abs(distance - ring_radius) <= ring_width / 2 and (angle >= 270.0 or angle <= 180.0)
            # 进度头的圆点，落在 180° 的位置（弧的终点）
            head_x = cx + ring_radius * math.cos(math.radians(180))
            head_y = cy + ring_radius * math.sin(math.radians(180))
            on_head = math.hypot(fx - head_x, fy - head_y) <= head_radius

            if on_ring or on_head:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((red, green, blue, 255))
        rows.append(bytes(row))
    return b"".join(rows)


def png_bytes(size: int) -> bytes:
    raw = render(size)
    compressed = zlib.compress(raw, 9)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def ico_bytes(sizes: list[int]) -> bytes:
    images = [(size, png_bytes(size)) for size in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    payload = b""
    for size, data in images:
        dimension = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        payload += data
    return header + entries + payload


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (32, 128, 256):
        target = OUT / f"{size}x{size}.png"
        target.write_bytes(png_bytes(size))
        print(f"写入 {target.relative_to(OUT.parent.parent)}")
    ico = OUT / "icon.ico"
    ico.write_bytes(ico_bytes([16, 32, 48, 256]))
    print(f"写入 {ico.relative_to(OUT.parent.parent)}")


if __name__ == "__main__":
    main()
