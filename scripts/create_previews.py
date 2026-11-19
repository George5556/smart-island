"""Рисует превью острова для README без запуска рабочего стола."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from island_widget import IslandMode, IslandWindow  # noqa: E402
from system_monitors import MediaSnapshot  # noqa: E402

CANVAS_WIDTH = 1000
CANVAS_HEIGHT = 360
ISLAND_WIDTH = 380
ISLAND_HEIGHT = 115


def render_island() -> QPixmap:
    island = IslandWindow()
    island._mode = IslandMode.EXPANDED
    island._capsule_width = float(ISLAND_WIDTH)
    island._capsule_height = float(ISLAND_HEIGHT)
    island.resize(ISLAND_WIDTH, ISLAND_HEIGHT)
    island.set_discord_presence_state(True, "connected")
    island.apply_media_snapshot(
        MediaSnapshot(
            is_available=True,
            title="Midnight City",
            artist="M83",
            album="Hurry Up, We're Dreaming",
            source_application="Mozilla Firefox",
            playback_status="playing",
            position_seconds=64.0,
            duration_seconds=244.0,
        )
    )
    island._media_position_base = 64.0
    pixmap = QPixmap(ISLAND_WIDTH, ISLAND_HEIGHT)
    pixmap.fill(Qt.GlobalColor.transparent)
    island.render(pixmap)
    return pixmap


def build_canvas(island_pixmap: QPixmap) -> QPixmap:
    canvas = QPixmap(CANVAS_WIDTH, CANVAS_HEIGHT)
    canvas.fill(QColor("#08090C"))

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    background = QLinearGradient(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT)
    background.setColorAt(0.0, QColor("#0B1020"))
    background.setColorAt(0.55, QColor("#0D1118"))
    background.setColorAt(1.0, QColor("#141017"))
    painter.fillRect(QRectF(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT), background)

    glow = QRadialGradient(
        QPointF(CANVAS_WIDTH * 0.32, CANVAS_HEIGHT * 0.45),
        420.0,
    )
    glow.setColorAt(0.0, QColor(94, 234, 212, 28))
    glow.setColorAt(0.55, QColor(96, 165, 250, 12))
    glow.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(QRectF(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT), glow)

    island_x = (CANVAS_WIDTH - ISLAND_WIDTH) / 2
    island_y = (CANVAS_HEIGHT - ISLAND_HEIGHT) / 2
    painter.drawPixmap(int(island_x), int(island_y), island_pixmap)

    painter.setPen(QColor("#F5F5F7"))
    title_font = painter.font()
    title_font.setPixelSize(26)
    title_font.setBold(True)
    painter.setFont(title_font)
    painter.drawText(
        QRectF(0, 28, CANVAS_WIDTH, 38),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "DOROGOY ISLAND",
    )

    subtitle_font = title_font
    subtitle_font.setPixelSize(13)
    subtitle_font.setBold(False)
    painter.setFont(subtitle_font)
    painter.setPen(QColor("#8B8B96"))
    painter.drawText(
        QRectF(0, CANVAS_HEIGHT - 60, CANVAS_WIDTH, 24),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "Медиа, громкость, CPU/RAM и Discord Rich Presence",
    )
    painter.end()
    return canvas


def main() -> int:
    application = QApplication(sys.argv)
    docs_directory = PROJECT_ROOT / "docs"
    docs_directory.mkdir(parents=True, exist_ok=True)

    island = render_island()
    canvas = build_canvas(island)
    output = docs_directory / "preview-island.png"
    canvas.save(str(output), "PNG")

    print(f"preview: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
