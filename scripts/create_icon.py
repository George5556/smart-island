"""Создаёт assets/smart_island.ico из иконки, нарисованной в main.py."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QBuffer, QIODevice
from PyQt6.QtGui import QGuiApplication, QImage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from main import create_island_icon_pixmap  # noqa: E402

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _png_bytes(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data


def build_ico(images: list[QImage]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(images))
    entries: list[bytes] = []
    payloads: list[bytes] = []
    offset = 6 + 16 * len(images)
    for image in images:
        payload = _png_bytes(image)
        width = 0 if image.width() >= 256 else image.width()
        height = 0 if image.height() >= 256 else image.height()
        entries.append(
            struct.pack(
                "<BBBBHHII",
                width,
                height,
                0,
                0,
                1,
                32,
                len(payload),
                offset,
            )
        )
        payloads.append(payload)
        offset += len(payload)
    return header + b"".join(entries) + b"".join(payloads)


def main() -> int:
    application = QGuiApplication(sys.argv)
    assets_directory = PROJECT_ROOT / "assets"
    assets_directory.mkdir(parents=True, exist_ok=True)

    images: list[QImage] = []
    for size in ICON_SIZES:
        pixmap = create_island_icon_pixmap(size)
        images.append(
            pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32)
        )

    icon_path = assets_directory / "smart_island.ico"
    icon_path.write_bytes(build_ico(images))

    preview_path = assets_directory / "smart_island_256.png"
    images[-1].save(str(preview_path), "PNG")

    print(f"icon: {icon_path} ({icon_path.stat().st_size} bytes)")
    print(f"preview: {preview_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
