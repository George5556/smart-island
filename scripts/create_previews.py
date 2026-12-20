"""Рисует превью и галерею острова для README без запуска рабочего стола."""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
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
    IDLE_HEIGHT,
    IDLE_WIDTH,
    IslandMode,
    IslandWindow,
    TOAST_HEIGHT,
    TOAST_WIDTH,
    WIN_HEIGHT,
    WIN_WIDTH,
)
from system_monitors import (  # noqa: E402
    MediaSnapshot,
    SystemStatsSnapshot,
    UsbDriveEvent,
)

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

FONT_FAMILY = ["Segoe UI Variable Display", "Segoe UI", "Arial"]


def font(pixel_size: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    result = QFont()
    result.setFamilies(FONT_FAMILY)
    result.setPixelSize(int(round(pixel_size)))
    result.setWeight(weight)
    return result


def new_island(media: MediaSnapshot = MediaSnapshot()) -> IslandWindow:
    island = IslandWindow()
    island._reduced_motion = False
    island._audio_reactive_enabled = False
    island._audio_levels = None
    island.apply_media_snapshot(media)
    island._media_accent_current = QColor(ACCENT_COLOR)
    island._media_accent_target = QColor(ACCENT_COLOR)
    island._artwork_pop = 0.0
    island._displayed_cpu = 28.0
    island._displayed_memory = 54.0
    island._visual_phase = 1.6
    island._clock_display = "21:40"
    island._media_position_base = 64.0
    island._media_position_stamp = time.monotonic()
    return island


def set_expanded(island: IslandWindow) -> IslandWindow:
    island._mode = IslandMode.EXPANDED
    island._animation_manager.snap_size(EXPANDED_WIDTH, EXPANDED_HEIGHT)
    return island


def render_window_pixmap(island: IslandWindow, scale: int = 2) -> QPixmap:
    pixmap = QPixmap(WIN_WIDTH * scale, WIN_HEIGHT * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    island.render(painter, QPoint(0, 0))
    painter.end()
    return pixmap


def draw_background(
    painter: QPainter, width: float, height: float
) -> None:
    background = QLinearGradient(0, 0, width, height)
    background.setColorAt(0.0, QColor("#0B1020"))
    background.setColorAt(0.55, QColor("#0D1118"))
    background.setColorAt(1.0, QColor("#141017"))
    painter.fillRect(QRectF(0, 0, width, height), background)

    teal_glow = QColor(ACCENT_COLOR)
    teal_glow.setAlpha(22)
    violet_glow = QColor("#A78BFA")
    violet_glow.setAlpha(18)

    left = QRadialGradient(QPointF(width * 0.16, height * 0.75), width * 0.45)
    left.setColorAt(0.0, teal_glow)
    left.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(QRectF(0, 0, width, height), left)

    right = QRadialGradient(QPointF(width * 0.86, height * 0.2), width * 0.42)
    right.setColorAt(0.0, violet_glow)
    right.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(QRectF(0, 0, width, height), right)


def build_preview_card(island: IslandWindow) -> QPixmap:
    pixmap = QPixmap(CANVAS_WIDTH * CANVAS_SCALE, CANVAS_HEIGHT * CANVAS_SCALE)
    pixmap.setDevicePixelRatio(CANVAS_SCALE)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    draw_background(painter, CANVAS_WIDTH, CANVAS_HEIGHT)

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

    painter.setFont(font(26, QFont.Weight.DemiBold))
    painter.setPen(QColor("#F5F5F7"))
    painter.drawText(
        QRectF(0, 32, CANVAS_WIDTH, 38),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "DOROGOY ISLAND",
    )

    painter.setFont(font(13))
    painter.setPen(QColor("#8B8B96"))
    painter.drawText(
        QRectF(0, CANVAS_HEIGHT - 58, CANVAS_WIDTH, 24),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "Волна появления, медиа, громкость, CPU/RAM и Discord Rich Presence",
    )
    painter.end()
    return pixmap


def build_wave_strip() -> QPixmap:
    island = new_island(SAMPLE_MEDIA)
    island._mode = IslandMode.IDLE
    island._hovered = True
    island._animation_manager.snap_size(IDLE_WIDTH, IDLE_HEIGHT)
    island._mode = IslandMode.EXPANDED
    island._animation_manager.animate_size(
        EXPANDED_WIDTH, EXPANDED_HEIGHT, use_spring=True
    )
    base = time.monotonic()
    targets = (0.10, 0.20, 0.34, 0.52)
    frames: list[tuple[QPixmap, float]] = []
    current = 0.0
    for target in targets:
        steps = max(1, int(round((target - current) * 60.0)))
        for _ in range(steps):
            current += 1.0 / 60.0
            island._advance(1.0 / 60.0, base + current)
        wave = island._animation_manager._wave
        original_start = wave["start"] if wave is not None else None
        if wave is not None:
            wave["start"] = time.monotonic() - current
        frames.append((render_window_pixmap(island), current))
        if wave is not None and original_start is not None:
            wave["start"] = original_start

    width, height = 1400, 330
    scale = 2
    pixmap = QPixmap(width * scale, height * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(QColor("#08090C"))

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    draw_background(painter, width, height)

    painter.setFont(font(23, QFont.Weight.DemiBold))
    painter.setPen(QColor("#F5F5F7"))
    painter.drawText(QPointF(36, 48), "Волна появления")

    painter.setFont(font(12))
    painter.setPen(QColor("#8B8B96"))
    painter.drawText(
        QPointF(36, 70),
        "Пружина, световой фронт из центра, кольцо и подсветка кромки",
    )

    margin_x = 36.0
    gap = 20.0
    cell_width = (width - margin_x * 2.0 - gap * 3.0) / 4.0
    frame_height = cell_width * WIN_HEIGHT / WIN_WIDTH
    frame_y = 100.0

    for index, (frame, elapsed) in enumerate(frames):
        cell_x = margin_x + index * (cell_width + gap)
        painter.save()
        painter.translate(cell_x, frame_y)
        painter.scale(cell_width / WIN_WIDTH, cell_width / WIN_WIDTH)
        painter.drawPixmap(QPointF(0, 0), frame)
        painter.restore()

        painter.setPen(QColor("#3A3D46"))
        painter.drawLine(
            QPointF(cell_x, frame_y + frame_height + 16),
            QPointF(cell_x + 20, frame_y + frame_height + 16),
        )
        painter.setPen(QColor("#9A9CA4"))
        painter.setFont(font(11, QFont.Weight.Medium))
        painter.drawText(
            QPointF(cell_x + 28, frame_y + frame_height + 20),
            f"{(elapsed * 1000):.0f} мс" if index < 3 else "раскрыто",
        )

    painter.setFont(font(10.5))
    painter.setPen(QColor("#66666E"))
    painter.drawText(
        QRectF(36, height - 34, width - 72, 16),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "Капсула 380×115 внутри окна 440×160 · пружина 560/0.84 · волна 560 мс",
    )
    painter.end()
    return pixmap


def build_states_sheet() -> QPixmap:
    stats = SystemStatsSnapshot(
        cpu_percent=34.0,
        memory_percent=52.0,
        memory_used_gigabytes=8.2,
        memory_total_gigabytes=16.0,
        logical_cores=8,
    )

    media_island = set_expanded(new_island(SAMPLE_MEDIA))

    dashboard_island = new_island()
    dashboard_island._system_stats = stats
    dashboard_island._displayed_cpu = 34.0
    dashboard_island._displayed_memory = 52.0

    for index in range(44):
        dashboard_island._cpu_history.append(
            max(8.0, min(90.0, 34.0 + 9.0 * math.sin(index / 4.2) + 4.0 * math.sin(index / 1.7)))
        )
        dashboard_island._memory_history.append(
            max(30.0, min(80.0, 52.0 + 4.0 * math.sin(index / 6.0 + 0.8)))
        )
    set_expanded(dashboard_island)

    volume_island = new_island()
    volume_island._volume_initialized = True
    volume_island._volume_level = 66
    volume_island._displayed_volume = 66.0
    volume_island._toast_kind = None
    volume_island._mode = IslandMode.VOLUME_TOAST
    volume_island._animation_manager.snap_size(TOAST_WIDTH, TOAST_HEIGHT)

    usb_island = new_island()
    usb_island._usb_event = UsbDriveEvent(
        connected=True,
        drive_letter="E",
        volume_label="USB",
        total_bytes=31554371584,
        free_bytes=0,
    )
    usb_island._mode = IslandMode.USB_TOAST
    usb_island._animation_manager.snap_size(TOAST_WIDTH, TOAST_HEIGHT)

    tiles = (
        (media_island, "Медиа-панель", "Обложка, трек, управление, перемотка и Discord RPC"),
        (dashboard_island, "Дашборд", "CPU и RAM с графиками, быстрый буфер для файлов"),
        (volume_island, "Громкость", "Колесо мыши, перетаскивание, mute кликом по динамику"),
        (usb_island, "USB-накопитель", "Подключение и извлечение с переходом в проводник"),
    )

    width, height = 1200, 560
    scale = 2
    pixmap = QPixmap(width * scale, height * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(QColor("#08090C"))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    draw_background(painter, width, height)

    margin = 24.0
    gap = 20.0
    cell_width = (width - margin * 2.0 - gap) / 2.0
    cell_height = (height - margin * 2.0 - gap) / 2.0

    for index, (island, title, description) in enumerate(tiles):
        column = index % 2
        row = index // 2
        cell_x = margin + column * (cell_width + gap)
        cell_y = margin + row * (cell_height + gap)

        panel = QPainterPath()
        panel.addRoundedRect(QRectF(cell_x, cell_y, cell_width, cell_height), 16.0, 16.0)
        painter.fillPath(panel, QColor(13, 16, 22, 235))
        painter.setPen(QColor(255, 255, 255, 22))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(panel)

        frame = render_window_pixmap(island)
        frame_width = 474.0
        frame_height = frame_width * WIN_HEIGHT / WIN_WIDTH
        frame_x = cell_x + (cell_width - frame_width) / 2.0
        frame_y = cell_y + 12.0
        painter.save()
        painter.translate(frame_x, frame_y)
        painter.scale(frame_width / WIN_WIDTH, frame_width / WIN_WIDTH)
        painter.drawPixmap(QPointF(0, 0), frame)
        painter.restore()

        painter.setFont(font(13, QFont.Weight.DemiBold))
        painter.setPen(QColor("#F2F3F5"))
        painter.drawText(QPointF(cell_x + 22, cell_y + 208), title)
        painter.setFont(font(10.5))
        painter.setPen(QColor("#8B8B96"))
        painter.drawText(QPointF(cell_x + 22, cell_y + 226), description)

    painter.end()
    return pixmap


def main() -> int:
    application = QApplication.instance() or QApplication(sys.argv)
    docs_directory = PROJECT_ROOT / "docs"
    docs_directory.mkdir(parents=True, exist_ok=True)

    island = set_expanded(new_island(SAMPLE_MEDIA))
    preview_card = build_preview_card(island)
    preview_card.save(str(docs_directory / "preview-island.png"), "PNG")

    wave_strip = build_wave_strip()
    wave_strip.save(str(docs_directory / "preview-wave.png"), "PNG")

    states_sheet = build_states_sheet()
    states_sheet.save(str(docs_directory / "preview-states.png"), "PNG")

    print(f"preview: {docs_directory / 'preview-island.png'}")
    print(f"wave:    {docs_directory / 'preview-wave.png'}")
    print(f"states:  {docs_directory / 'preview-states.png'}")
    del application
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
