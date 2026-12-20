"""Рисует превью острова для README без запуска рабочего стола."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from island_widget import (  # noqa: E402
    ACCENT_COLOR,
    EXPANDED_HEIGHT,
    EXPANDED_WIDTH,
    IslandMode,
    IslandWindow,
    WIN_HEIGHT,
    WIN_WIDTH,
)
from system_monitors import MediaSnapshot  # noqa: E402

CANVAS_WIDTH = 1000
CANVAS_HEIGHT = 360
CANVAS_SCALE = 2

SAMPLE_MEDIA = MediaSnapshot(
    is_available=True,
    title="Midnight City",
    artist="M83",
    album="Hurry Up, We're Dreaming",
    source_application="Mozilla Firefox",
    playback_status="playing",
    position_seconds=64.0,
    duration_seconds=244.0,
)


def render_island_window() -> IslandWindow:
    island = IslandWindow()
    island.apply_media_snapshot(SAMPLE_MEDIA)
    island._media_accent_current = QColor(ACCENT_COLOR)
    island._media_accent_target = QColor(ACCENT_COLOR)
    island._artwork_pop = 0.0
    island._displayed_cpu = 28.0
    island._displayed_memory = 54.0
    island._visual_phase = 1.6
    island._media_position_base = 64.0
    island._media_position_stamp = time.monotonic()
    island._mode = IslandMode.EXPANDED
    island._animation_manager.snap_size(EXPANDED_WIDTH, EXPANDED_HEIGHT)
    return island


def build_canvas(island: IslandWindow) -> QPixmap:
    pixmap = QPixmap(CANVAS_WIDTH * CANVAS_SCALE, CANVAS_HEIGHT * CANVAS_SCALE)
    pixmap.setDevicePixelRatio(CANVAS_SCALE)
    pixmap.fill(QColor("#08090C"))

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    background = QLinearGradient(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT)
    background.setColorAt(0.0, QColor("#0B1020"))
    background.setColorAt(0.55, QColor("#0D1118"))
    background.setColorAt(1.0, QColor("#141017"))
    painter.fillRect(QRectF(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT), background)

    glow = QRadialGradient(
        QPointF(CANVAS_WIDTH * 0.5, CANVAS_HEIGHT * 0.58), 360.0
    )
    accent_glow = QColor(ACCENT_COLOR)
    accent_glow.setAlpha(24)
    glow.setColorAt(0.0, accent_glow)
    accent_soft = QColor(96, 165, 250)
    accent_soft.setAlpha(10)
    glow.setColorAt(0.6, accent_soft)
    glow.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(QRectF(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT), glow)

    island_x = (CANVAS_WIDTH - WIN_WIDTH) / 2.0
    island_y = 118.0
    island.render(painter, QPoint(int(island_x), int(island_y)))

    title_font = QFont()
    title_font.setFamilies(["Segoe UI Variable Display", "Segoe UI", "Arial"])
    title_font.setPixelSize(26)
    title_font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(title_font)
    painter.setPen(QColor("#F5F5F7"))
    painter.drawText(
        QRectF(0, 32, CANVAS_WIDTH, 38),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "DOROGOY ISLAND",
    )

    subtitle_font = QFont(title_font)
    subtitle_font.setPixelSize(13)
    subtitle_font.setWeight(QFont.Weight.Normal)
    painter.setFont(subtitle_font)
    painter.setPen(QColor("#8B8B96"))
    painter.drawText(
        QRectF(0, CANVAS_HEIGHT - 58, CANVAS_WIDTH, 24),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "Волна появления, медиа, громкость, CPU/RAM и Discord Rich Presence",
    )
    painter.end()
    return pixmap


def main() -> int:
    application = QApplication.instance() or QApplication(sys.argv)
    docs_directory = PROJECT_ROOT / "docs"
    docs_directory.mkdir(parents=True, exist_ok=True)

    island = render_island_window()
    canvas = build_canvas(island)
    output = docs_directory / "preview-island.png"
    canvas.save(str(output), "PNG")

    print(f"preview: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
