"""Отрисовка «умного док-острова» и управление его состояниями."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import math
import os
import time
from collections import deque
from enum import Enum
from pathlib import Path
from typing import NamedTuple, Optional

from PyQt6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QWidget

from app_state import load_state, update_state
from system_monitors import MediaSnapshot, SystemStatsSnapshot, UsbDriveEvent, VolumeSnapshot


LOGGER = logging.getLogger(__name__)

IDLE_WIDTH = 170
IDLE_HEIGHT = 34
EXPANDED_WIDTH = 380
EXPANDED_HEIGHT = 115
TOAST_WIDTH = 280
TOAST_HEIGHT = 46
# Окно постоянного размера: капсула растёт внутри него, SetWindowPos не
# вызывается на каждом кадре анимации.
WIN_WIDTH = 440
WIN_HEIGHT = 160
ISLAND_TOP = 12

BACKGROUND_TOP_COLOR = QColor("#101014")
BACKGROUND_BOTTOM_COLOR = QColor("#0B0B0E")
BACKGROUND_COLOR = QColor("#0C0C0E")
BORDER_COLOR = QColor("#222228")
SURFACE_COLOR = QColor("#141418")
SURFACE_HOVER_COLOR = QColor("#1D1D23")
PRIMARY_TEXT_COLOR = QColor("#F5F5F7")
SECONDARY_TEXT_COLOR = QColor("#9A9AA2")
TERTIARY_TEXT_COLOR = QColor("#66666E")
ACCENT_COLOR = QColor("#5EEAD4")
ACCENT_BLUE_COLOR = QColor("#60A5FA")
ACCENT_VIOLET_COLOR = QColor("#A78BFA")
ACCENT_GREEN_COLOR = QColor("#34D399")
ACCENT_AMBER_COLOR = QColor("#FBBF24")
ACCENT_RED_COLOR = QColor("#F87171")

VOLUME_TOAST_DURATION_MS = 2000
USB_TOAST_DURATION_MS = 2500
EXPAND_DURATION_MS = 560
COLLAPSE_DURATION_MS = 300
TOAST_OPEN_DURATION_MS = 470
SLIDE_DURATION_MS = 380
ACTIVE_TICK_MS = 16
IDLE_TICK_MS = 33
WAVE_DURATION_SECONDS = 0.56
WAVE_TOAST_DURATION_SECONDS = 0.47
SLIDE_DURATION_SECONDS = SLIDE_DURATION_MS / 1000.0
REDUCED_EXPAND_SECONDS = 0.15
REDUCED_COLLAPSE_SECONDS = 0.11
REDUCED_SLIDE_SECONDS = 0.14

# Пружина капсулы: (жёсткость, относительное демпфирование).
SPRING_EXPAND = (560.0, 0.84)
SPRING_COLLAPSE = (760.0, 1.0)

# Волна появления (вариант «Фронт волны»).
WAVE_RING_ALPHA = 0.26
WAVE_RING_GROW = 17.0
WAVE_HALO_ALPHA = 0.22
WAVE_CREST_ALPHA = 0.16
WAVE_RIM_ALPHA = 0.72
WAVE_SLIDE_PX = 13.0
WAVE_REVEAL_BAND = 86.0
WAVE_TARGET_MARGIN = 64.0

GLOBAL_HOTKEY_ID = 0x5349
HOTKEY_DESCRIPTION = "Ctrl+Alt+Space"
HISTORY_POINTS = 44


class IslandMode(Enum):
    IDLE = "idle"
    EXPANDED = "expanded"
    VOLUME_TOAST = "volume_toast"
    USB_TOAST = "usb_toast"


class ToastKind(Enum):
    VOLUME = "volume"
    USB = "usb"


def _smoothstep(value: float) -> float:
    clamped = max(0.0, min(1.0, value))
    return clamped * clamped * (3.0 - 2.0 * clamped)


def _lerp(start: float, end: float, progress: float) -> float:
    return start + (end - start) * progress


_FONT_CACHE: dict[tuple[int, int], QFont] = {}
_FONT_METRICS_CACHE: dict[tuple[int, int], QFontMetricsF] = {}


def _make_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """Возвращает копию шрифта из кэша: QFont неявно разделяет данные."""
    key = (int(pixel_size), int(weight.value))
    template = _FONT_CACHE.get(key)
    if template is None:
        template = QFont()
        template.setFamilies(["Segoe UI Variable Display", "Segoe UI", "Arial"])
        template.setPixelSize(pixel_size)
        template.setWeight(weight)
        template.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        _FONT_CACHE[key] = template
    return QFont(template)


def _make_metrics(
    pixel_size: int,
    weight: QFont.Weight = QFont.Weight.Normal,
    letter_spacing: float = 0.0,
) -> QFontMetricsF:
    """Кэширует метрики шрифта: не создаём QFontMetricsF в каждом кадре."""
    key = (
        int(pixel_size),
        int(weight.value),
        int(round(letter_spacing * 100.0)),
    )
    metrics = _FONT_METRICS_CACHE.get(key)
    if metrics is None:
        font = _make_font(pixel_size, weight)
        if letter_spacing:
            font.setLetterSpacing(
                QFont.SpacingType.AbsoluteSpacing, letter_spacing
            )
        metrics = QFontMetricsF(font)
        _FONT_METRICS_CACHE[key] = metrics
    return metrics


def _ease_out_cubic(progress: float) -> float:
    clamped = max(0.0, min(1.0, progress))
    return 1.0 - (1.0 - clamped) ** 3


def _ease_in_out_cubic(progress: float) -> float:
    clamped = max(0.0, min(1.0, progress))
    if clamped < 0.5:
        return 4.0 * clamped * clamped * clamped
    return 1.0 - ((-2.0 * clamped + 2.0) ** 3) / 2.0


def detect_reduced_motion() -> bool:
    """Системная настройка Windows «Эффекты анимации» выключена."""
    try:
        enabled = ctypes.c_int(1)
        spi_get_client_area_animation = 0x1042
        if ctypes.windll.user32.SystemParametersInfoW(
            spi_get_client_area_animation, 0, ctypes.byref(enabled), 0
        ):
            return not bool(enabled.value)
    except Exception:
        LOGGER.debug("Не удалось прочитать настройку анимаций Windows", exc_info=True)
    return False


def _format_binary_size(byte_count: int) -> str:
    if byte_count <= 0:
        return "объём неизвестен"
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ")
    value = float(byte_count)
    unit_index = 0
    while value >= 1024.0 and unit_index < len(units) - 1:
        value /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{int(value)} {units[unit_index]}"
    return f"{value:.1f}".replace(".", ",") + f" {units[unit_index]}"


def _rounded_path(rectangle: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rectangle, radius, radius)
    return path


def _color_with_alpha(color: QColor, alpha: int) -> QColor:
    result = QColor(color)
    result.setAlpha(max(0, min(255, alpha)))
    return result


def _mix_colors(first: QColor, second: QColor, progress: float) -> QColor:
    clamped = max(0.0, min(1.0, progress))
    return QColor(
        int(round(_lerp(first.red(), second.red(), clamped))),
        int(round(_lerp(first.green(), second.green(), clamped))),
        int(round(_lerp(first.blue(), second.blue(), clamped))),
        int(round(_lerp(first.alpha(), second.alpha(), clamped))),
    )


def _format_time(seconds: float) -> str:
    total_seconds = max(0, int(round(seconds)))
    minutes, remaining_seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{remaining_seconds:02d}"
    return f"{minutes}:{remaining_seconds:02d}"


class WaveFrame(NamedTuple):
    """Срез волны появления для текущего кадра."""

    t: float
    radius: float
    envelope: float
    target_width: float
    kind: str


class IslandAnimationManager(QObject):
    """Пружины капсулы, волна появления и слайд — один шаг за кадр."""

    size_animation_finished = pyqtSignal()
    slide_animation_finished = pyqtSignal()

    def __init__(self, window: "IslandWindow") -> None:
        super().__init__(window)
        self._window = window
        self._width = float(window.capsuleWidth)
        self._height = float(window.capsuleHeight)
        self._target_width = self._width
        self._target_height = self._height
        self._velocity_width = 0.0
        self._velocity_height = 0.0
        self._phase = "expand"
        self._tween: Optional[dict] = None
        self._wave: Optional[dict] = None
        self._size_animating = False

        self._slide_offset = float(window.windowTopOffset)
        self._slide_target = self._slide_offset
        self._slide_from = self._slide_offset
        self._slide_start = 0.0
        self._slide_duration = SLIDE_DURATION_SECONDS
        self._slide_active = False

    def _springs_settled(self) -> bool:
        return (
            self._width == self._target_width
            and self._height == self._target_height
            and self._velocity_width == 0.0
            and self._velocity_height == 0.0
        )

    @property
    def springs_settled(self) -> bool:
        return self._tween is None and self._springs_settled()

    @property
    def is_size_animating(self) -> bool:
        return self._size_animating or self._wave is not None

    @property
    def is_slide_animating(self) -> bool:
        return self._slide_active

    @property
    def is_animating(self) -> bool:
        return self.is_size_animating or self._slide_active

    def animate_size(
        self,
        target_width: float,
        target_height: float,
        use_spring: bool,
        duration_ms: int = EXPAND_DURATION_MS,
        force: bool = False,
    ) -> None:
        target_width = float(target_width)
        target_height = float(target_height)
        same_target = (
            target_width == self._target_width and target_height == self._target_height
        )
        animating = (
            self._wave is not None
            or self._tween is not None
            or self._velocity_width != 0.0
            or self._velocity_height != 0.0
            or self._width != target_width
            or self._height != target_height
        )
        if not force and same_target and animating:
            return

        self._target_width = target_width
        self._target_height = target_height
        self._phase = "expand" if use_spring else "collapse"
        now = time.monotonic()
        kind = (
            "toast"
            if target_width == float(TOAST_WIDTH) and target_height == float(TOAST_HEIGHT)
            else "expand"
        )

        if self._window.reduced_motion:
            duration = (
                REDUCED_EXPAND_SECONDS if use_spring else REDUCED_COLLAPSE_SECONDS
            )
            self._tween = {
                "from_w": self._width,
                "from_h": self._height,
                "to_w": target_width,
                "to_h": target_height,
                "start": now,
                "duration": duration,
                "collapse": not use_spring,
            }
            self._wave = None
            self._velocity_width = 0.0
            self._velocity_height = 0.0
        else:
            self._tween = None
            if use_spring:
                duration = (
                    WAVE_TOAST_DURATION_SECONDS
                    if kind == "toast"
                    else WAVE_DURATION_SECONDS
                )
                self._wave = {
                    "start": now,
                    "duration": duration,
                    "target_width": target_width,
                    "kind": kind,
                }
            else:
                self._wave = None
        self._size_animating = True
        self._window._wake_ticker()

    def snap_size(self, target_width: float, target_height: float) -> None:
        self._target_width = float(target_width)
        self._target_height = float(target_height)
        self._width = self._target_width
        self._height = self._target_height
        self._velocity_width = 0.0
        self._velocity_height = 0.0
        self._tween = None
        self._wave = None
        self._size_animating = False
        self._window._set_capsule_size(self._width, self._height)

    def switch_to_reduced_tween(self) -> None:
        """Превращает текущую анимацию в короткий fade без волны."""
        self._wave = None
        self._tween = {
            "from_w": self._width,
            "from_h": self._height,
            "to_w": self._target_width,
            "to_h": self._target_height,
            "start": time.monotonic(),
            "duration": (
                REDUCED_COLLAPSE_SECONDS
                if self._phase == "collapse"
                else REDUCED_EXPAND_SECONDS
            ),
            "collapse": self._phase == "collapse",
        }
        self._velocity_width = 0.0
        self._velocity_height = 0.0
        self._size_animating = True

    def wave_frame(self, now: float) -> Optional[WaveFrame]:
        if self._wave is None or self._window.reduced_motion:
            return None
        wave = self._wave
        t = max(0.0, min(1.0, (now - wave["start"]) / wave["duration"]))
        radius = _ease_out_cubic(t) * (wave["target_width"] / 2.0 + WAVE_TARGET_MARGIN)
        envelope = min(1.0, t * 9.0) * (max(0.0, 1.0 - t) ** 1.35)
        return WaveFrame(t, radius, envelope, wave["target_width"], wave["kind"])

    def step(self, dt: float, now: float) -> None:
        if self._tween is not None:
            tween = self._tween
            progress = max(
                0.0, min(1.0, (now - tween["start"]) / tween["duration"])
            )
            eased = (
                _ease_in_out_cubic(progress)
                if tween["collapse"]
                else _ease_out_cubic(progress)
            )
            self._width = tween["from_w"] + (tween["to_w"] - tween["from_w"]) * eased
            self._height = tween["from_h"] + (tween["to_h"] - tween["from_h"]) * eased
            if progress >= 1.0:
                self._width = tween["to_w"]
                self._height = tween["to_h"]
                self._tween = None
            self._window._set_capsule_size(self._width, self._height)
        elif not self._springs_settled():
            stiffness, damping_ratio = (
                SPRING_COLLAPSE if self._phase == "collapse" else SPRING_EXPAND
            )
            damping = 2.0 * damping_ratio * math.sqrt(stiffness)
            dt_sim = min(0.07, dt)
            steps = max(1, int(math.ceil(dt_sim / (1.0 / 240.0))))
            step_h = dt_sim / steps
            for _ in range(steps):
                accel = (
                    -stiffness * (self._width - self._target_width)
                    - damping * self._velocity_width
                )
                self._velocity_width += accel * step_h
                self._width += self._velocity_width * step_h
                accel = (
                    -stiffness * (self._height - self._target_height)
                    - damping * self._velocity_height
                )
                self._velocity_height += accel * step_h
                self._height += self._velocity_height * step_h

            if (
                abs(self._width - self._target_width) < 0.04
                and abs(self._velocity_width) < 0.7
            ):
                self._width = self._target_width
                self._velocity_width = 0.0
            if (
                abs(self._height - self._target_height) < 0.04
                and abs(self._velocity_height) < 0.7
            ):
                self._height = self._target_height
                self._velocity_height = 0.0
            self._width = max(1.0, self._width)
            self._height = max(1.0, self._height)
            self._window._set_capsule_size(self._width, self._height)

        if self._wave is not None and now - self._wave["start"] >= self._wave["duration"]:
            self._wave = None

        if (
            self._tween is None
            and self._wave is None
            and self._springs_settled()
            and self._size_animating
        ):
            self._size_animating = False
            self.size_animation_finished.emit()

        if self._slide_active:
            progress = max(
                0.0, min(1.0, (now - self._slide_start) / self._slide_duration)
            )
            offset = _lerp(
                self._slide_from, self._slide_target, _ease_in_out_cubic(progress)
            )
            self._slide_offset = offset
            self._window._set_slide_offset(offset)
            if progress >= 1.0:
                self._slide_active = False
                self._slide_offset = self._slide_target
                self._window._set_slide_offset(self._slide_target)
                self.slide_animation_finished.emit()

    def slide_to(self, target_offset: float, force: bool = False) -> None:
        target = float(target_offset)
        if not force and self._slide_active and self._slide_target == target:
            return
        self._slide_from = float(self._window.windowTopOffset)
        self._slide_target = target
        self._slide_start = time.monotonic()
        self._slide_duration = (
            REDUCED_SLIDE_SECONDS
            if self._window.reduced_motion
            else SLIDE_DURATION_SECONDS
        )
        self._slide_active = True
        self._window._wake_ticker()

    def snap_slide(self, target_offset: float) -> None:
        self._slide_active = False
        self._slide_target = float(target_offset)
        self._slide_from = self._slide_target
        self._window.windowTopOffset = self._slide_target


class IslandWindow(QWidget):
    """Капсула поверх всех окон: рендер, ввод и машина состояний."""

    media_control_requested = pyqtSignal(str)
    media_seek_requested = pyqtSignal(float)
    volume_change_requested = pyqtSignal(int)
    volume_mute_requested = pyqtSignal()
    open_drive_requested = pyqtSignal(str)
    context_menu_requested = pyqtSignal()
    hotkey_pressed = pyqtSignal()
    discord_presence_toggle_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("DOROGOY ISLAND")
        self.setFixedSize(WIN_WIDTH, WIN_HEIGHT)

        stored_state = load_state()
        stored_reduced_motion = stored_state.get("reduced_motion")
        if isinstance(stored_reduced_motion, bool):
            self._reduced_motion = stored_reduced_motion
        else:
            self._reduced_motion = detect_reduced_motion()
        stored_audio_reactive = stored_state.get("audio_reactive")
        self._audio_reactive_enabled = (
            stored_audio_reactive
            if isinstance(stored_audio_reactive, bool)
            else True
        )
        self._audio_monitor_available = False
        self._audio_levels: Optional[tuple[float, float, float, float]] = None

        self._capsule_width = float(IDLE_WIDTH)
        self._capsule_height = float(IDLE_HEIGHT)
        self._slide_offset = 0.0
        self._primary_screen = None
        self._capsule_path = _rounded_path(
            QRectF(0.0, 0.0, IDLE_WIDTH, IDLE_HEIGHT), IDLE_HEIGHT / 2.0
        )
        self._capsule_hit_path = QPainterPath()
        self._refresh_capsule_path()

        self._mode = IslandMode.IDLE
        self._toast_kind: Optional[ToastKind] = None
        self._hovered = False
        self._hovered_control: Optional[str] = None
        self._suspended = False
        self._fullscreen_active = False
        self._is_hidden_by_suppression = False
        self._interaction_enabled = True

        self._media = MediaSnapshot()
        self._system_stats = SystemStatsSnapshot()
        self._volume_level = 0
        self._volume_muted = False
        self._volume_initialized = False
        self._displayed_volume = 0.0
        self._displayed_cpu = 0.0
        self._displayed_memory = 0.0
        self._usb_event: Optional[UsbDriveEvent] = None
        self._drop_file_path: Optional[str] = self._load_persisted_buffer()
        self._drag_start_position: Optional[QPoint] = None
        self._drag_export_active = False
        self._drag_hover_active = False

        self._artwork_key = ""
        self._artwork_pixmap: Optional[QPixmap] = None
        self._artwork_pop = 0.0
        self._media_accent_current = QColor(ACCENT_COLOR)
        self._media_accent_target = QColor(ACCENT_COLOR)
        self._marquee_offset_pixels = 0.0
        self._title_width = 0.0
        self._marquee_needed = False
        self._marquee_title = ""
        self._clock_display = time.strftime("%H:%M")

        self._halo_sprites: dict[int, QPixmap] = {}
        self._glow_cache_key: Optional[tuple[int, int, int, int]] = None
        self._glow_cache_brush: Optional[QBrush] = None
        self._paint_wave: Optional[WaveFrame] = None
        self._paint_cx = EXPANDED_WIDTH / 2.0
        self._paint_now = time.monotonic()

        self._media_position_base = 0.0
        self._media_position_stamp = time.monotonic()
        self._last_reported_position = -1.0
        self._seek_settle_until = 0.0
        self._progress_scrub_active = False
        self._seek_preview_seconds = 0.0
        self._progress_hit_rectangle = QRectF()
        self._progress_track_rectangle = QRectF()

        self._volume_icon_rectangle = QRectF()
        self._volume_bar_rectangle = QRectF()
        self._volume_bar_bounds = (0.0, 1.0)
        self._volume_scrub_active = False
        self._last_volume_command = -1

        self._cpu_history: deque[float] = deque(maxlen=HISTORY_POINTS)
        self._memory_history: deque[float] = deque(maxlen=HISTORY_POINTS)

        self._media_control_rectangles: dict[str, QRectF] = {}
        self._discord_toggle_rectangle = QRectF()
        self._discord_presence_enabled = True
        self._discord_presence_status = "connecting"
        self._usb_open_rectangle = QRectF()
        self._drop_zone_rectangle = QRectF()
        self._file_chip_rectangle = QRectF()
        self._clear_file_rectangle = QRectF()

        self._visual_phase = 0.0
        self._last_tick = time.monotonic()

        self._animation_manager = IslandAnimationManager(self)
        self._animation_manager.size_animation_finished.connect(
            self._on_size_animation_finished
        )
        self._animation_manager.slide_animation_finished.connect(
            self._on_slide_animation_finished
        )

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._toast_timer.timeout.connect(self._finish_toast)

        # Единственный тикер анимации: single-shot, запускается только когда
        # есть движение, и засыпает, когда на экране ничего не меняется.
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.timeout.connect(self._on_frame_tick)

        self._clock_timer = QTimer(self)
        self._clock_timer.setSingleShot(True)
        self._clock_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._clock_timer.timeout.connect(self._on_clock_tick)

        self._refresh_title_metrics()
        self._bind_primary_screen()
        self._position_window()
        QGuiApplication.instance().primaryScreenChanged.connect(
            self._on_primary_screen_changed
        )
        self._schedule_clock_tick()

    # ----- свойства размеров и смещения ----------------------------------
    @property
    def capsuleWidth(self) -> float:
        return self._capsule_width

    @property
    def capsuleHeight(self) -> float:
        return self._capsule_height

    @property
    def windowTopOffset(self) -> float:
        return self._slide_offset

    @windowTopOffset.setter
    def windowTopOffset(self, value: float) -> None:
        self._set_slide_offset(float(value))

    @property
    def reduced_motion(self) -> bool:
        return self._reduced_motion

    def set_reduced_motion(self, enabled: bool, persist: bool = True) -> None:
        """Включает или выключает облегчённые анимации."""
        enabled = bool(enabled)
        if persist:
            update_state(reduced_motion=enabled)
        if self._reduced_motion == enabled:
            return
        self._reduced_motion = enabled
        if enabled:
            self._marquee_offset_pixels = 0.0
            self._displayed_cpu = self._system_stats.cpu_percent
            self._displayed_memory = self._system_stats.memory_percent
            self._displayed_volume = float(self._volume_level)
            self._media_accent_current = QColor(self._media_accent_target)
            self._artwork_pop = 0.0
            if self._animation_manager.is_size_animating:
                self._animation_manager.switch_to_reduced_tween()
        self.update()
        self._wake_ticker()
        LOGGER.info(
            "Уменьшенное движение: %s", "включено" if enabled else "выключено"
        )

    @property
    def audio_reactive_enabled(self) -> bool:
        return self._audio_reactive_enabled

    @property
    def audio_monitor_available(self) -> bool:
        return self._audio_monitor_available

    def set_audio_reactive_enabled(self, enabled: bool, persist: bool = True) -> None:
        """Включает или выключает реакцию полосок эквалайзера на звук."""
        enabled = bool(enabled)
        if persist:
            update_state(audio_reactive=enabled)
        if self._audio_reactive_enabled == enabled:
            return
        self._audio_reactive_enabled = enabled
        if not enabled:
            self._audio_levels = None
        self.update()
        self._wake_ticker()
        LOGGER.info(
            "Реакция эквалайзера на музыку: %s",
            "включена" if enabled else "выключена",
        )

    def set_audio_reactive_available(self, available: bool) -> None:
        self._audio_monitor_available = bool(available)
        if not available:
            self._audio_levels = None
            if self._mode is IslandMode.IDLE:
                self.update()

    def apply_audio_levels(self, levels) -> None:
        """Принимает 4 уровня 0..1 от фонового анализатора звука."""
        if levels is None:
            self._audio_levels = None
            if (
                self._audio_reactive_enabled
                and not self._reduced_motion
                and self._mode is IslandMode.IDLE
            ):
                self.update()
            return
        try:
            clean = tuple(
                max(0.0, min(1.0, float(value))) for value in levels
            )
        except (TypeError, ValueError):
            return
        if len(clean) != 4:
            return
        self._audio_levels = clean  # type: ignore[assignment]
        if (
            self._audio_reactive_enabled
            and not self._reduced_motion
            and self._media.is_playing
        ):
            if self._mode is IslandMode.IDLE:
                self._wake_ticker()

    def _set_capsule_size(self, width: float, height: float) -> None:
        width = max(1.0, float(width))
        height = max(1.0, float(height))
        if width == self._capsule_width and height == self._capsule_height:
            return
        self._capsule_width = width
        self._capsule_height = height
        self._refresh_capsule_path()
        self.update()

    def _set_slide_offset(self, offset: float) -> None:
        offset = float(offset)
        if offset == self._slide_offset:
            return
        self._slide_offset = offset
        self._position_window()
        self.update()

    def _capsule_offset(self) -> tuple[float, float]:
        return ((WIN_WIDTH - self._capsule_width) / 2.0, float(ISLAND_TOP))

    def _to_capsule_point(self, point: QPointF) -> QPointF:
        offset_x, offset_y = self._capsule_offset()
        return QPointF(point.x() - offset_x, point.y() - offset_y)

    # ----- геометрия и экраны --------------------------------------------
    def _bind_primary_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if self._primary_screen is screen:
            return
        if self._primary_screen is not None:
            try:
                self._primary_screen.geometryChanged.disconnect(self._position_window)
            except (TypeError, RuntimeError):
                pass
        self._primary_screen = screen
        if screen is not None:
            screen.geometryChanged.connect(self._position_window)

    def _on_primary_screen_changed(self, screen) -> None:
        self._primary_screen = screen
        self._bind_primary_screen()
        self._position_window()

    def _position_window(self) -> None:
        screen = self._primary_screen or QGuiApplication.primaryScreen()
        if screen is None:
            return
        screen_geometry = screen.geometry()
        x = screen_geometry.x() + (screen_geometry.width() - WIN_WIDTH) // 2
        y = screen_geometry.top() + int(round(self._slide_offset))
        target_rectangle = QRect(x, y, WIN_WIDTH, WIN_HEIGHT)
        if self.geometry() != target_rectangle:
            self.setGeometry(target_rectangle)

    def _refresh_capsule_path(self) -> None:
        radius = self.capsule_radius
        width = self._capsule_width
        height = self._capsule_height
        self._capsule_path = _rounded_path(QRectF(0.0, 0.0, width, height), radius)
        self._capsule_border_path = _rounded_path(
            QRectF(0.5, 0.5, max(1.0, width - 1.0), max(1.0, height - 1.0)),
            max(1.0, radius - 0.5),
        )
        offset_x, offset_y = self._capsule_offset()
        self._capsule_hit_path = self._capsule_path.translated(offset_x, offset_y)

    @property
    def capsule_radius(self) -> float:
        return min(self._capsule_height / 2.0, 30.0)

    def present(self) -> None:
        """Показывает остров, не забирая фокус у активного окна."""
        if self._suspended or self._fullscreen_active:
            return
        self._is_hidden_by_suppression = False
        self._position_window()
        if not self.isVisible():
            self.show()
        self.raise_()
        self._wake_ticker()
        QTimer.singleShot(80, self._update_hover_from_cursor)

    def _update_hover_from_cursor(self) -> None:
        if not self.isVisible() or not self._interaction_enabled:
            return
        local_point = self._to_capsule_point(QPointF(self.mapFromGlobal(QCursor.pos())))
        is_inside = self._capsule_path.contains(local_point)
        if is_inside and not self._hovered:
            self._hovered = True
            self._expand_if_possible()
        elif not is_inside and self._hovered:
            self._hovered = False
            self._collapse_if_possible()

    # ----- публичные обновления состояния --------------------------------
    def apply_media_snapshot(self, snapshot: MediaSnapshot) -> None:
        previous_title = self._media.title
        previous_artwork_key = self._artwork_key
        extrapolated_position = self._display_position_seconds()
        now = time.monotonic()
        self._media = snapshot
        if snapshot.artwork_key != previous_artwork_key:
            self._artwork_key = snapshot.artwork_key
            self._artwork_pixmap, accent_color = self._decode_artwork(
                snapshot.artwork_bytes
            )
            self._media_accent_target = accent_color or QColor(ACCENT_COLOR)
            media_visible = (
                self._mode is IslandMode.EXPANDED and self._media.is_active
            )
            self._artwork_pop = (
                1.0
                if snapshot.artwork_key and media_visible and not self._reduced_motion
                else 0.0
            )
        if not snapshot.is_available:
            self._media_accent_target = QColor(ACCENT_COLOR)
        if self._reduced_motion:
            self._media_accent_current = QColor(self._media_accent_target)
        if snapshot.title != previous_title:
            self._marquee_offset_pixels = 0.0
            self._refresh_title_metrics()
        if snapshot.is_private:
            self._marquee_offset_pixels = 0.0
        if now >= self._seek_settle_until:
            reported_position = max(0.0, snapshot.position_seconds)
            reported_changed = (
                self._last_reported_position < 0.0
                or abs(reported_position - self._last_reported_position) > 0.05
            )
            if snapshot.is_playing:
                # Некоторые плееры (например, Яндекс Музыка) обновляют позицию
                # только при смене трека или паузе. В таком случае продолжаем
                # считать время локально, чтобы полоса прогресса не замирала.
                if reported_changed:
                    self._media_position_base = reported_position
                    self._media_position_stamp = now
            else:
                # На паузе фиксируем наиболее правдоподобную позицию: если
                # плеер прислал устаревшее значение, оставляем досчитанное.
                self._media_position_base = max(
                    reported_position, extrapolated_position
                )
                self._media_position_stamp = now
            self._last_reported_position = reported_position
        self.update()
        self._wake_ticker()

    def _refresh_title_metrics(self) -> None:
        title = self._media.display_title
        if title == self._marquee_title:
            return
        self._marquee_title = title
        self._title_width = _make_metrics(15, QFont.Weight.DemiBold).horizontalAdvance(
            title
        )
        self._marquee_needed = self._title_width > (EXPANDED_WIDTH - 120.0)

    def set_discord_presence_state(self, enabled: bool, status: str = "") -> None:
        """Синхронизирует кнопку RPC с состоянием присутствия."""
        enabled = bool(enabled)
        changed = enabled != self._discord_presence_enabled
        if status and status != self._discord_presence_status:
            self._discord_presence_status = status
            changed = True
        if changed:
            self._discord_presence_enabled = enabled
            self.update()

    def apply_system_stats(self, snapshot: SystemStatsSnapshot) -> None:
        self._system_stats = snapshot
        self._cpu_history.append(max(0.0, min(100.0, snapshot.cpu_percent)))
        self._memory_history.append(max(0.0, min(100.0, snapshot.memory_percent)))
        if self._reduced_motion:
            self._displayed_cpu = max(0.0, min(100.0, snapshot.cpu_percent))
            self._displayed_memory = max(0.0, min(100.0, snapshot.memory_percent))
            if self._mode is IslandMode.EXPANDED and not self._is_expanded_media():
                self.update()
        elif self._mode is IslandMode.EXPANDED and not self._is_expanded_media():
            # Будим тикер только когда дашборд реально виден на экране.
            self._wake_ticker()

    def apply_volume_snapshot(self, snapshot: VolumeSnapshot) -> None:
        if not snapshot.is_available:
            return
        previous_level = self._volume_level
        previous_muted = self._volume_muted
        was_initialized = self._volume_initialized
        self._volume_level = snapshot.level_percent
        self._volume_muted = snapshot.muted
        self._volume_initialized = True
        if not self._volume_scrub_active:
            self._last_volume_command = snapshot.level_percent
        if not was_initialized:
            self._displayed_volume = float(snapshot.level_percent)
        changed = (
            was_initialized
            and (
                snapshot.level_percent != previous_level
                or snapshot.muted != previous_muted
            )
        )
        if changed and self._interaction_enabled:
            if self._toast_kind is not ToastKind.USB:
                self._show_toast(ToastKind.VOLUME)
            else:
                self.update()
        elif self._toast_kind is ToastKind.VOLUME:
            self._toast_timer.start(VOLUME_TOAST_DURATION_MS)
        if self._reduced_motion:
            self._displayed_volume = float(self._volume_level)
        if self._toast_kind is ToastKind.VOLUME:
            self.update()
            self._wake_ticker()

    def _load_persisted_buffer(self) -> Optional[str]:
        state = load_state()
        file_path = state.get("buffer_file")
        if isinstance(file_path, str) and os.path.isfile(file_path):
            return os.path.abspath(file_path)
        return None

    def _save_persisted_buffer(self) -> None:
        file_path = self._drop_file_path
        update_state(
            buffer_file=os.path.abspath(file_path) if file_path else ""
        )

    def apply_usb_event(self, event: UsbDriveEvent) -> None:
        self._usb_event = event
        if self._interaction_enabled:
            self._show_toast(ToastKind.USB)

    def set_fullscreen_active(self, is_fullscreen: bool) -> None:
        if self._fullscreen_active == is_fullscreen:
            return
        self._fullscreen_active = is_fullscreen
        self._apply_suppression_state(animated=True)

    def set_suspended(self, suspended: bool) -> None:
        if self._suspended == suspended:
            return
        self._suspended = suspended
        self._apply_suppression_state(animated=True)

    @property
    def is_suspended(self) -> bool:
        return self._suspended

    @property
    def is_suppressed(self) -> bool:
        return self._suspended or self._fullscreen_active

    def _apply_suppression_state(self, animated: bool) -> None:
        should_hide = self.is_suppressed
        self._interaction_enabled = not should_hide
        if should_hide:
            self._hovered = False
            self._hovered_control = None
            self.unsetCursor()
            if not self.isVisible():
                self._is_hidden_by_suppression = True
                self._mode = IslandMode.IDLE
                self._toast_kind = None
                self._toast_timer.stop()
                self._usb_event = None
                self._animation_manager.snap_size(IDLE_WIDTH, IDLE_HEIGHT)
                self._stop_ticker()
                return
            hidden_offset = -float(WIN_HEIGHT + 60)
            if animated:
                self._animation_manager.slide_to(hidden_offset, force=True)
            else:
                self._animation_manager.snap_slide(hidden_offset)
                self.hide()
                self._is_hidden_by_suppression = True
                self._stop_ticker()
        else:
            self._is_hidden_by_suppression = False
            self._position_window()
            if not self.isVisible():
                self.show()
            self.raise_()
            self._animation_manager.slide_to(0.0, force=True)
            self._wake_ticker()
            QTimer.singleShot(90, self._update_hover_from_cursor)

    def _on_slide_animation_finished(self) -> None:
        if self.is_suppressed:
            if self.isVisible():
                self.hide()
            self._is_hidden_by_suppression = True
            self._mode = IslandMode.IDLE
            self._toast_kind = None
            self._toast_timer.stop()
            self._usb_event = None
            self._animation_manager.snap_size(IDLE_WIDTH, IDLE_HEIGHT)
            self._stop_ticker()
        else:
            self._is_hidden_by_suppression = False
            self._wake_ticker()

    def _on_size_animation_finished(self) -> None:
        self.update()

    # ----- тикер: сон, 30 fps в покое, 60 fps в движении -----------------
    def _accent_needs_smoothing(self) -> bool:
        return max(
            abs(self._media_accent_current.red() - self._media_accent_target.red()),
            abs(self._media_accent_current.green() - self._media_accent_target.green()),
            abs(self._media_accent_current.blue() - self._media_accent_target.blue()),
        ) > 0

    def _volume_needs_smoothing(self) -> bool:
        return (
            self._volume_initialized
            and abs(self._displayed_volume - float(self._volume_level)) > 0.05
        )

    def _stats_need_smoothing(self) -> bool:
        cpu_target = max(0.0, min(100.0, self._system_stats.cpu_percent))
        memory_target = max(0.0, min(100.0, self._system_stats.memory_percent))
        return (
            abs(self._displayed_cpu - cpu_target) > 0.2
            or abs(self._displayed_memory - memory_target) > 0.2
        )

    def _only_idle_motion(self) -> bool:
        return (
            not self._animation_manager.is_animating
            and self._mode is IslandMode.IDLE
            and self._media.is_playing
            and not self._reduced_motion
            and not self._accent_needs_smoothing()
            and self._artwork_pop <= 0.001
        )

    def _needs_continuous_updates(self) -> bool:
        if self._animation_manager.is_animating:
            return True
        if not self._reduced_motion and self._accent_needs_smoothing():
            return True
        if self._artwork_pop > 0.001:
            return True
        if self._mode is IslandMode.EXPANDED:
            if self._is_expanded_media():
                if self._media.is_playing:
                    return True
                if self._marquee_needed and not self._reduced_motion:
                    return True
            elif not self._reduced_motion and self._stats_need_smoothing():
                return True
        if (
            self._mode is IslandMode.IDLE
            and self._media.is_playing
            and not self._reduced_motion
        ):
            return True
        if (
            self._toast_kind is ToastKind.VOLUME
            and not self._reduced_motion
            and self._volume_needs_smoothing()
        ):
            return True
        return False

    def _wake_ticker(self) -> None:
        if self._is_hidden_by_suppression or not self.isVisible():
            return
        if not self._needs_continuous_updates():
            return
        if self._frame_timer.isActive():
            return
        self._last_tick = time.monotonic()
        self._frame_timer.start(
            IDLE_TICK_MS if self._only_idle_motion() else ACTIVE_TICK_MS
        )

    def _schedule_next_tick(self, now: float) -> None:
        if self._is_hidden_by_suppression or not self.isVisible():
            return
        if not self._needs_continuous_updates():
            return
        self._last_tick = now
        self._frame_timer.start(
            IDLE_TICK_MS if self._only_idle_motion() else ACTIVE_TICK_MS
        )

    def _stop_ticker(self) -> None:
        if self._frame_timer.isActive():
            self._frame_timer.stop()

    def _on_frame_tick(self) -> None:
        now = time.monotonic()
        delta_seconds = min(0.06, max(0.001, now - self._last_tick))
        self._last_tick = now
        self._advance(delta_seconds, now)
        self.update()
        self._schedule_next_tick(now)

    def _schedule_clock_tick(self) -> None:
        current = time.time()
        next_minute = (int(current) // 60 + 1) * 60 + 0.08
        delay_ms = max(500, int((next_minute - current) * 1000))
        self._clock_timer.start(delay_ms)

    def _on_clock_tick(self) -> None:
        self._clock_display = time.strftime("%H:%M")
        if self.isVisible():
            self.update()
        self._schedule_clock_tick()

    # ----- машина состояний ----------------------------------------------
    def _expand_if_possible(self) -> None:
        if self.is_suppressed or self._toast_kind is not None:
            return
        if self._mode is IslandMode.EXPANDED:
            return
        self._mode = IslandMode.EXPANDED
        self._hovered = True
        self._animation_manager.animate_size(
            EXPANDED_WIDTH,
            EXPANDED_HEIGHT,
            use_spring=True,
            duration_ms=EXPAND_DURATION_MS,
        )
        self.update()

    def _collapse_if_possible(self) -> None:
        if self._toast_kind is not None:
            return
        if self._mode is IslandMode.IDLE:
            return
        self._mode = IslandMode.IDLE
        self._animation_manager.animate_size(
            IDLE_WIDTH,
            IDLE_HEIGHT,
            use_spring=False,
            duration_ms=COLLAPSE_DURATION_MS,
        )
        self.update()

    def _show_toast(self, kind: ToastKind) -> None:
        if self.is_suppressed:
            return
        target_mode = (
            IslandMode.VOLUME_TOAST if kind is ToastKind.VOLUME else IslandMode.USB_TOAST
        )
        already_active = self._toast_kind is kind and self._mode is target_mode
        self._toast_kind = kind
        self._mode = target_mode
        duration = (
            VOLUME_TOAST_DURATION_MS
            if kind is ToastKind.VOLUME
            else USB_TOAST_DURATION_MS
        )
        self._toast_timer.start(duration)
        if not already_active:
            self._animation_manager.animate_size(
                TOAST_WIDTH,
                TOAST_HEIGHT,
                use_spring=True,
                duration_ms=TOAST_OPEN_DURATION_MS,
            )
        self.update()
        self._wake_ticker()

    def _finish_toast(self) -> None:
        if self._toast_kind is None:
            return
        self._toast_kind = None
        self._usb_event = None
        if self.is_suppressed:
            self._mode = IslandMode.IDLE
            self._animation_manager.snap_size(IDLE_WIDTH, IDLE_HEIGHT)
            return
        if self._hovered:
            self._mode = IslandMode.EXPANDED
            self._animation_manager.animate_size(
                EXPANDED_WIDTH,
                EXPANDED_HEIGHT,
                use_spring=True,
                duration_ms=EXPAND_DURATION_MS,
            )
        else:
            self._mode = IslandMode.IDLE
            self._animation_manager.animate_size(
                IDLE_WIDTH,
                IDLE_HEIGHT,
                use_spring=False,
                duration_ms=COLLAPSE_DURATION_MS,
            )
        self.update()

    # ----- плавное обновление визуальных значений ------------------------
    def _advance(self, delta_seconds: float, now: float) -> None:
        self._animation_manager.step(delta_seconds, now)
        self._visual_phase += delta_seconds

        cpu_target = max(0.0, min(100.0, self._system_stats.cpu_percent))
        memory_target = max(0.0, min(100.0, self._system_stats.memory_percent))

        if self._reduced_motion:
            self._displayed_cpu = cpu_target
            self._displayed_memory = memory_target
            if self._volume_initialized:
                self._displayed_volume = float(self._volume_level)
            self._media_accent_current = QColor(self._media_accent_target)
            self._artwork_pop = 0.0
        else:
            smoothing = 1.0 - math.exp(-delta_seconds * 7.5)
            if abs(self._displayed_cpu - cpu_target) > 0.15:
                self._displayed_cpu += (cpu_target - self._displayed_cpu) * smoothing
                if abs(self._displayed_cpu - cpu_target) < 0.15:
                    self._displayed_cpu = cpu_target
            else:
                self._displayed_cpu = cpu_target

            if abs(self._displayed_memory - memory_target) > 0.15:
                self._displayed_memory += (
                    memory_target - self._displayed_memory
                ) * smoothing
                if abs(self._displayed_memory - memory_target) < 0.15:
                    self._displayed_memory = memory_target
            else:
                self._displayed_memory = memory_target

            if self._volume_initialized:
                volume_delta = float(self._volume_level) - self._displayed_volume
                if abs(volume_delta) > 0.05:
                    self._displayed_volume += volume_delta * (
                        1.0 - math.exp(-delta_seconds * 10.0)
                    )
                    if abs(self._displayed_volume - float(self._volume_level)) < 0.05:
                        self._displayed_volume = float(self._volume_level)
                else:
                    self._displayed_volume = float(self._volume_level)

            if self._media_accent_current != self._media_accent_target:
                self._media_accent_current = _mix_colors(
                    self._media_accent_current,
                    self._media_accent_target,
                    1.0 - math.exp(-delta_seconds * 6.5),
                )
                if max(
                    abs(
                        self._media_accent_current.red()
                        - self._media_accent_target.red()
                    ),
                    abs(
                        self._media_accent_current.green()
                        - self._media_accent_target.green()
                    ),
                    abs(
                        self._media_accent_current.blue()
                        - self._media_accent_target.blue()
                    ),
                ) < 1:
                    self._media_accent_current = QColor(self._media_accent_target)

            if self._artwork_pop > 0.0:
                self._artwork_pop = max(0.0, self._artwork_pop - delta_seconds * 3.4)

        if (
            self._mode is IslandMode.EXPANDED
            and self._is_expanded_media()
            and self._marquee_needed
            and not self._reduced_motion
        ):
            self._marquee_offset_pixels += delta_seconds * 26.0
            cycle_width = self._title_width + 42.0
            if self._marquee_offset_pixels > cycle_width:
                self._marquee_offset_pixels -= cycle_width

    def _is_expanded_media(self) -> bool:
        return self._media.is_active

    def _display_position_seconds(self) -> float:
        duration = max(0.0, self._media.duration_seconds)
        if self._progress_scrub_active:
            position = self._seek_preview_seconds
        else:
            position = self._media_position_base
            if self._media.is_playing:
                position += max(0.0, time.monotonic() - self._media_position_stamp)
        if duration > 0.0:
            position = min(position, duration)
        return max(0.0, position)

    def _position_from_x(self, x_coordinate: float) -> float:
        track = self._progress_track_rectangle
        if track.width() <= 0.0:
            return 0.0
        ratio = (x_coordinate - track.left()) / track.width()
        ratio = max(0.0, min(1.0, ratio))
        return ratio * max(0.0, self._media.duration_seconds)

    def _set_volume_from_x(self, x_coordinate: float) -> None:
        left, right = self._volume_bar_bounds
        if right <= left:
            return
        ratio = (x_coordinate - left) / (right - left)
        percent = max(0, min(100, int(round(max(0.0, min(1.0, ratio)) * 100))))
        self._volume_level = percent
        if self._reduced_motion:
            self._displayed_volume = float(percent)
        if percent != self._last_volume_command:
            self._last_volume_command = percent
            self.volume_change_requested.emit(percent)
        self._toast_timer.start(VOLUME_TOAST_DURATION_MS)
        self.update()
        self._wake_ticker()

    def _show_volume_feedback(self) -> None:
        if not self._volume_initialized:
            return
        if self._toast_kind is ToastKind.USB:
            self.update()
            return
        if self._toast_kind is ToastKind.VOLUME:
            self._toast_timer.start(VOLUME_TOAST_DURATION_MS)
            self.update()
            self._wake_ticker()
            return
        self._show_toast(ToastKind.VOLUME)

    def _clear_buffer(self) -> None:
        self._drop_file_path = None
        self._drag_start_position = None
        self._save_persisted_buffer()
        self.update()

    # ----- события мыши и клавиатуры -------------------------------------
    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if not self._interaction_enabled or not self.isVisible():
            return
        # Окно больше капсулы: реагируем на вход только в пределах капсулы.
        local_point = self._to_capsule_point(event.position())
        if self._capsule_path.contains(local_point):
            self._hovered = True
            if self._toast_kind is None:
                self._expand_if_possible()
            self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hovered = False
        self._hovered_control = None
        self.unsetCursor()
        if self._toast_kind is None and not self._drag_export_active:
            self._collapse_if_possible()
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        point = self._to_capsule_point(event.position())

        if self._toast_kind is ToastKind.VOLUME:
            if self._volume_icon_rectangle.contains(point):
                self.volume_mute_requested.emit()
                self._toast_timer.start(VOLUME_TOAST_DURATION_MS)
                self.update()
                event.accept()
                return
            if self._volume_bar_rectangle.contains(point):
                self._volume_scrub_active = True
                self._set_volume_from_x(point.x())
                event.accept()
                return

        if (
            self._toast_kind is ToastKind.USB
            and self._usb_open_rectangle.contains(point)
            and self._usb_event is not None
            and self._usb_event.connected
        ):
            self.open_drive_requested.emit(self._usb_event.drive_letter + ":\\")
            event.accept()
            return

        if (
            self._mode is IslandMode.EXPANDED
            and self._media.is_active
            and self._discord_toggle_rectangle.contains(point)
        ):
            self.discord_presence_toggle_requested.emit()
            self.update()
            event.accept()
            return

        if (
            self._mode is IslandMode.EXPANDED
            and self._media.is_active
            and self._media.duration_seconds > 0.0
            and self._progress_hit_rectangle.contains(point)
        ):
            self._progress_scrub_active = True
            self._seek_preview_seconds = self._position_from_x(point.x())
            self.update()
            event.accept()
            return

        if self._mode is IslandMode.EXPANDED and self._media.is_active:
            for control_name, control_rectangle in self._media_control_rectangles.items():
                if control_rectangle.contains(point):
                    self.media_control_requested.emit(control_name)
                    event.accept()
                    return

        if (
            self._mode is IslandMode.EXPANDED
            and not self._media.is_active
            and self._clear_file_rectangle.contains(point)
            and self._drop_file_path
        ):
            self._clear_buffer()
            event.accept()
            return

        if (
            self._mode is IslandMode.EXPANDED
            and not self._media.is_active
            and self._file_chip_rectangle.contains(point)
            and self._drop_file_path
        ):
            self._drag_start_position = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = self._to_capsule_point(event.position())
        if self._volume_scrub_active and self._toast_kind is ToastKind.VOLUME:
            self._set_volume_from_x(point.x())
            return
        if self._progress_scrub_active:
            self._seek_preview_seconds = self._position_from_x(point.x())
            self.update()
            return
        if (
            self._drag_start_position is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and self._drop_file_path
        ):
            distance = (
                event.position().toPoint() - self._drag_start_position
            ).manhattanLength()
            if distance >= QApplication.startDragDistance():
                self._drag_start_position = None
                self._start_file_drag()
                return

        if not self._capsule_path.contains(point):
            if self._hovered:
                self._hovered = False
                self._hovered_control = None
                self.unsetCursor()
                if self._toast_kind is None and not self._drag_export_active:
                    self._collapse_if_possible()
                self.update()
            return

        if self._interaction_enabled and not self._hovered:
            self._hovered = True
            if self._toast_kind is None:
                self._expand_if_possible()

        control = self._control_at(point)
        if control != self._hovered_control:
            self._hovered_control = control
            if control is not None:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif (
                self._mode is IslandMode.EXPANDED
                and not self._media.is_active
                and self._file_chip_rectangle.contains(point)
                and self._drop_file_path
            ):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._volume_scrub_active = False
        if self._progress_scrub_active:
            preview = self._seek_preview_seconds
            self._progress_scrub_active = False
            self._media_position_base = preview
            self._media_position_stamp = time.monotonic()
            self._seek_settle_until = time.monotonic() + 1.2
            self.media_seek_requested.emit(preview)
            self.update()
        self._drag_start_position = None
        if self._hovered_control is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if not self._interaction_enabled or not self._volume_initialized:
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        fine_step = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step_percent = 1 if fine_step else 4
        notches = delta / 120.0
        new_level = max(
            0,
            min(
                100,
                int(round(self._volume_level + notches * step_percent)),
            ),
        )
        if new_level != self._volume_level:
            self._volume_level = new_level
            if self._reduced_motion:
                self._displayed_volume = float(new_level)
            self._last_volume_command = new_level
            self.volume_change_requested.emit(new_level)
            self._show_volume_feedback()
        event.accept()

    def _control_at(self, point: QPointF) -> Optional[str]:
        if self._toast_kind is ToastKind.VOLUME:
            if self._volume_icon_rectangle.contains(point):
                return "volume_mute"
            if self._volume_bar_rectangle.contains(point):
                return "volume_bar"
        if self._toast_kind is ToastKind.USB and self._usb_event is not None:
            if (
                self._usb_event.connected
                and self._usb_open_rectangle.contains(point)
            ):
                return "usb_open"
        if (
            self._mode is IslandMode.EXPANDED
            and self._media.is_active
            and self._discord_toggle_rectangle.contains(point)
        ):
            return "discord_presence"
        if (
            self._mode is IslandMode.EXPANDED
            and self._media.is_active
            and self._media.duration_seconds > 0.0
            and self._progress_hit_rectangle.contains(point)
        ):
            return "media_progress"
        if self._mode is IslandMode.EXPANDED and self._media.is_active:
            for control_name, control_rectangle in self._media_control_rectangles.items():
                if control_rectangle.contains(point):
                    return control_name
        if (
            self._mode is IslandMode.EXPANDED
            and not self._media.is_active
            and self._clear_file_rectangle.contains(point)
            and self._drop_file_path
        ):
            return "buffer_clear"
        return None

    def contextMenuEvent(self, event) -> None:
        self.context_menu_requested.emit()
        event.accept()

    # ----- перетаскивание файлов -----------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        # Окно больше капсулы, поэтому принимаем перетаскивание в пределах
        # всего окна: иначе OLE может отказать в приёме ещё на прозрачном поле.
        file_path = self._first_local_file_from_mime(event.mimeData())
        if file_path is None or self._media.is_active:
            event.ignore()
            return
        event.acceptProposedAction()
        self._drag_hover_active = True
        self._hovered = True
        if self._toast_kind is None:
            self._expand_if_possible()
        self.update()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._first_local_file_from_mime(event.mimeData()) is None:
            self._drag_hover_active = False
            event.ignore()
            return
        self._drag_hover_active = True
        event.acceptProposedAction()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._drag_hover_active = False
        if not self._drag_export_active:
            self._hovered = False
            if self._toast_kind is None:
                self._collapse_if_possible()
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        file_path = self._first_local_file_from_mime(event.mimeData())
        if file_path is None:
            event.ignore()
            return
        self._drop_file_path = file_path
        self._save_persisted_buffer()
        self._drag_hover_active = False
        self._hovered = True
        if self._toast_kind is None:
            self._expand_if_possible()
        event.acceptProposedAction()
        self.update()

    @staticmethod
    def _first_local_file_from_mime(mime_data) -> Optional[str]:
        if not mime_data.hasUrls():
            return None
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if local_path and os.path.isfile(local_path):
                return local_path
        return None

    def _start_file_drag(self) -> None:
        file_path = self._drop_file_path
        if not file_path:
            return
        local_path = Path(file_path)
        if not local_path.exists():
            self._drop_file_path = None
            self._save_persisted_buffer()
            self.update()
            return

        from PyQt6.QtCore import QMimeData

        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(str(local_path))])
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag_preview = self._build_drag_preview(local_path.name)
        drag.setPixmap(drag_preview)
        drag.setHotSpot(QPoint(18, 18))
        self._drag_export_active = True
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        try:
            drag.exec(Qt.DropAction.CopyAction)
        finally:
            self._drag_export_active = False
            self._drag_start_position = None
            self.unsetCursor()
            self._update_hover_from_cursor()

    def _build_drag_preview(self, file_name: str) -> QPixmap:
        pixel_ratio = max(1.0, self.devicePixelRatioF())
        preview_width = 230
        preview_height = 44
        preview = QPixmap(
            int(preview_width * pixel_ratio), int(preview_height * pixel_ratio)
        )
        preview.setDevicePixelRatio(pixel_ratio)
        preview.fill(Qt.GlobalColor.transparent)
        painter = QPainter(preview)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        panel_rectangle = QRectF(0.5, 0.5, preview_width - 1.0, preview_height - 1.0)
        painter.setPen(QPen(QColor("#38383F"), 1.0))
        painter.setBrush(QColor("#111115"))
        painter.drawRoundedRect(panel_rectangle, 11.0, 11.0)
        self._draw_file_glyph(
            painter, QRectF(12.0, 11.0, 22.0, 22.0), ACCENT_COLOR
        )
        font = _make_font(12, QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(PRIMARY_TEXT_COLOR)
        metrics = QFontMetricsF(font)
        elided = metrics.elidedText(file_name, Qt.TextElideMode.ElideMiddle, 165)
        painter.drawText(
            QRectF(44.0, 0.0, 172.0, preview_height),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )
        painter.end()
        return preview

    # ----- декодирование обложки ------------------------------------------
    @staticmethod
    def _decode_artwork(
        image_bytes: Optional[bytes],
    ) -> tuple[Optional[QPixmap], Optional[QColor]]:
        if not image_bytes:
            return None, None
        image = QImage()
        if not image.loadFromData(image_bytes):
            return None, None
        if image.isNull():
            return None, None
        accent_color = IslandWindow._extract_accent_color(image)
        source_size = min(image.width(), image.height())
        if source_size <= 0:
            return None, accent_color
        crop_x = (image.width() - source_size) // 2
        crop_y = (image.height() - source_size) // 2
        square = image.copy(crop_x, crop_y, source_size, source_size)
        target_pixels = 152
        scaled = square.scaled(
            target_pixels,
            target_pixels,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pixmap = QPixmap.fromImage(scaled)
        pixmap.setDevicePixelRatio(target_pixels / 76.0)
        return pixmap, accent_color

    @staticmethod
    def _extract_accent_color(image: QImage) -> Optional[QColor]:
        """Выбирает самый выразительный цвет обложки для акцентов интерфейса."""
        sample = image.scaled(
            28,
            28,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        buckets: dict[int, list[float]] = {}
        for y_coordinate in range(sample.height()):
            for x_coordinate in range(sample.width()):
                color = sample.pixelColor(x_coordinate, y_coordinate)
                if color.alpha() < 96:
                    continue
                hue = color.hsvHue()
                saturation = color.hsvSaturation()
                value = color.value()
                if hue < 0 or saturation < 55 or value < 55 or value > 252:
                    continue
                bucket = hue // 30
                weight = (saturation / 255.0) * (
                    0.35 + 0.65 * value / 255.0
                )
                entry = buckets.setdefault(bucket, [0.0, 0.0, 0.0, 0.0, 0.0])
                entry[0] += weight
                entry[1] += color.red() * weight
                entry[2] += color.green() * weight
                entry[3] += color.blue() * weight
                entry[4] += 1.0
        if not buckets:
            return None
        # Берём самый «весомый» оттенок, а не самый яркий одиночный пиксель:
        # маленький логотип на обложке не должен перекрашивать весь остров.
        strongest = max(buckets.values(), key=lambda entry: entry[0])
        total_weight = strongest[0]
        if total_weight <= 0.0 or strongest[4] < 6.0:
            return None
        average_color = QColor(
            int(round(strongest[1] / total_weight)),
            int(round(strongest[2] / total_weight)),
            int(round(strongest[3] / total_weight)),
        )
        return QColor.fromHsv(
            max(0, average_color.hsvHue()),
            max(130, min(255, int(average_color.hsvSaturation() * 1.18))),
            max(185, min(245, int(average_color.value() * 1.08))),
        )

    # ----- нативный hit-test и защита от активации ------------------------
    def nativeEvent(self, event_type, message):
        """Прозрачные зоны окна пропускают клики, капсула — нет.

        Важно: PyQt6 6.12 на Windows падает при вызове super().nativeEvent(),
        поэтому необработанные сообщения возвращаются как (False, 0).
        """
        try:
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and int(msg.wParam) == GLOBAL_HOTKEY_ID:
                self.hotkey_pressed.emit()
                return True, 0  # WM_HOTKEY
            if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                return True, 3  # MA_NOACTIVATE
            if msg.message == 0x0084:  # WM_NCHITTEST
                if (
                    not self.isVisible()
                    or self.is_suppressed
                    or not self._interaction_enabled
                ):
                    return True, -1  # HTTRANSPARENT
                x = ctypes.c_short(msg.lParam & 0xFFFF).value
                y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                # WM_NCHITTEST приходит в физических пикселях, а QPainter
                # и Qt-геометрия — в логических. Учитываем масштаб Windows.
                window_rectangle = ctypes.wintypes.RECT()
                if not ctypes.windll.user32.GetWindowRect(
                    int(self.winId()), ctypes.byref(window_rectangle)
                ):
                    return True, -1
                pixel_ratio = max(0.25, float(self.devicePixelRatioF()))
                local_x = (x - window_rectangle.left) / pixel_ratio
                local_y = (y - window_rectangle.top) / pixel_ratio
                if self._capsule_hit_path.contains(QPointF(local_x, local_y)):
                    return True, 1  # HTCLIENT
                return True, -1  # HTTRANSPARENT
        except Exception:
            LOGGER.debug("Обработка нативного сообщения", exc_info=True)
        return False, 0

    # ----- рендеринг ------------------------------------------------------
    def _reveal_at(self, anchor_x: float) -> tuple[float, float]:
        """Возвращает (alpha, сдвиг по X) элемента контента по фронту волны."""
        wave = self._paint_wave
        if wave is None:
            return 1.0, 0.0
        distance = abs(anchor_x - self._paint_cx)
        progress = max(0.0, min(1.0, (wave.radius - distance) / WAVE_REVEAL_BAND))
        alpha = _smoothstep(progress)
        eased = _ease_out_cubic(progress)
        if anchor_x > self._paint_cx:
            direction = 1.0
        elif anchor_x < self._paint_cx:
            direction = -1.0
        else:
            direction = 0.0
        return alpha, -direction * (1.0 - eased) * WAVE_SLIDE_PX

    def _halo_sprite(self) -> QPixmap:
        accent = self._media_accent_current
        key = accent.rgb()
        sprite = self._halo_sprites.get(key)
        if sprite is not None:
            return sprite
        size = 256
        sprite = QPixmap(size, size)
        sprite.fill(Qt.GlobalColor.transparent)
        sprite_painter = QPainter(sprite)
        sprite_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        gradient = QRadialGradient(size / 2.0, size / 2.0, size / 2.0)
        tint = _mix_colors(accent, QColor("#FFFFFF"), 0.12)
        gradient.setColorAt(
            0.0, _color_with_alpha(tint, int(round(255 * WAVE_HALO_ALPHA)))
        )
        gradient.setColorAt(
            0.55,
            _color_with_alpha(tint, int(round(255 * WAVE_HALO_ALPHA * 0.42))),
        )
        gradient.setColorAt(1.0, _color_with_alpha(tint, 0))
        sprite_painter.setPen(Qt.PenStyle.NoPen)
        sprite_painter.setBrush(gradient)
        sprite_painter.drawEllipse(QRectF(0.0, 0.0, size, size))
        sprite_painter.end()
        if len(self._halo_sprites) >= 6:
            self._halo_sprites.clear()
        self._halo_sprites[key] = sprite
        return sprite

    def _paint_wave_outer(
        self,
        painter: QPainter,
        cx: float,
        top: float,
        width: float,
        height: float,
        wave: WaveFrame,
    ) -> None:
        envelope = wave.envelope
        if envelope <= 0.002:
            return

        # Мягкое гало вокруг капсулы: кэшированный спрайт вместо градиента.
        sprite = self._halo_sprite()
        halo_width = width + 148.0
        halo_height = height + 128.0
        painter.save()
        painter.setOpacity(min(1.0, envelope))
        painter.drawPixmap(
            QRectF(
                cx - halo_width / 2.0,
                top + height / 2.0 - halo_height / 2.0,
                halo_width,
                halo_height,
            ),
            sprite,
            QRectF(sprite.rect()),
        )
        painter.restore()

        # Тонкое кольцо, расходящееся от капсулы.
        segment = wave.t
        if 0.0 < segment < 1.0:
            grow = _ease_out_cubic(segment) * WAVE_RING_GROW
            alpha = ((1.0 - segment) ** 2.2) * WAVE_RING_ALPHA
            if alpha > 0.003:
                ex = grow
                ey = grow * 0.6
                ring_rect = QRectF(
                    cx - width / 2.0 - ex,
                    top - ey,
                    width + ex * 2.0,
                    height + ey * 2.0,
                )
                ring_radius = min((height + ey * 2.0) / 2.0, 30.0 + ex)
                ring_color = _color_with_alpha(
                    _mix_colors(self._media_accent_current, QColor("#FFFFFF"), 0.35),
                    int(round(255 * alpha)),
                )
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(ring_color, 1.2))
                painter.drawPath(_rounded_path(ring_rect, ring_radius))

    def _paint_wave_crest(
        self, painter: QPainter, width: float, height: float, wave: WaveFrame
    ) -> None:
        if WAVE_CREST_ALPHA <= 0.0 or wave.envelope <= 0.002:
            return
        band = 56.0
        peak = WAVE_CREST_ALPHA * wave.envelope
        color = _mix_colors(self._media_accent_current, QColor("#FFFFFF"), 0.55)
        center = width / 2.0
        for sign in (-1.0, 1.0):
            peak_x = center + sign * wave.radius
            if peak_x + band < 0.0 or peak_x - band > width:
                continue
            gradient = QLinearGradient(peak_x - band, 0.0, peak_x + band, 0.0)
            for step in range(11):
                u = step / 10.0
                d = (u - 0.5) * 2.0
                alpha = peak * math.exp(-(d * d) * 3.4)
                gradient.setColorAt(
                    u, _color_with_alpha(color, int(round(255 * alpha)))
                )
            painter.fillRect(QRectF(peak_x - band, 0.0, band * 2.0, height), gradient)

    def _paint_wave_rim(
        self,
        painter: QPainter,
        width: float,
        height: float,
        radius: float,
        wave: WaveFrame,
    ) -> None:
        if WAVE_RIM_ALPHA <= 0.0 or wave.envelope <= 0.002:
            return
        gradient = QLinearGradient(0.0, 0.0, width, 0.0)
        steps = 28
        color = _mix_colors(self._media_accent_current, QColor("#FFFFFF"), 0.42)
        left_peak = width / 2.0 - wave.radius
        right_peak = width / 2.0 + wave.radius
        for index in range(steps + 1):
            x = width * index / steps
            d1 = (x - left_peak) / 24.0
            d2 = (x - right_peak) / 24.0
            alpha = WAVE_RIM_ALPHA * wave.envelope * (
                math.exp(-d1 * d1) + math.exp(-d2 * d2)
            )
            gradient.setColorAt(
                index / steps,
                _color_with_alpha(color, int(round(255 * min(0.8, alpha)))),
            )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QBrush(gradient), 1.25))
        painter.drawPath(self._capsule_border_path)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        width = float(self._capsule_width)
        height = float(self._capsule_height)
        if width < 2.0 or height < 2.0:
            painter.end()
            return

        now = time.monotonic()
        self._paint_now = now
        self._paint_wave = self._animation_manager.wave_frame(now)
        self._paint_cx = width / 2.0

        self._media_control_rectangles = {}
        self._usb_open_rectangle = QRectF()
        self._drop_zone_rectangle = QRectF()
        self._file_chip_rectangle = QRectF()
        self._clear_file_rectangle = QRectF()
        self._progress_hit_rectangle = QRectF()
        self._progress_track_rectangle = QRectF()
        self._volume_icon_rectangle = QRectF()
        self._volume_bar_rectangle = QRectF()

        offset_x, offset_y = self._capsule_offset()
        if self._paint_wave is not None:
            self._paint_wave_outer(
                painter,
                offset_x + width / 2.0,
                offset_y,
                width,
                height,
                self._paint_wave,
            )

        painter.save()
        painter.translate(offset_x, offset_y)

        radius = min(height / 2.0, 30.0)
        capsule_path = self._capsule_border_path

        background = QLinearGradient(0.0, 0.0, 0.0, height)
        background.setColorAt(0.0, BACKGROUND_TOP_COLOR)
        background.setColorAt(1.0, BACKGROUND_BOTTOM_COLOR)
        painter.fillPath(capsule_path, background)

        painter.save()
        painter.setClipPath(capsule_path)
        if self._mode in (IslandMode.VOLUME_TOAST, IslandMode.USB_TOAST):
            self._paint_toast_content(painter, width, height)
        else:
            self._paint_base_content(painter, width, height)
        if self._paint_wave is not None:
            self._paint_wave_crest(painter, width, height, self._paint_wave)
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(BORDER_COLOR, 1.0))
        painter.drawPath(capsule_path)
        if self._paint_wave is not None:
            self._paint_wave_rim(painter, width, height, radius, self._paint_wave)

        # Едва заметный блик по верхней кромке придаёт капсуле объём.
        highlight_gradient = QLinearGradient(10.0, 0.0, width - 10.0, 0.0)
        highlight_gradient.setColorAt(0.0, QColor(255, 255, 255, 0))
        highlight_gradient.setColorAt(0.5, QColor(255, 255, 255, 18))
        highlight_gradient.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(QPen(QBrush(highlight_gradient), 1.0))
        painter.drawLine(QPointF(10.0, 0.9), QPointF(width - 10.0, 0.9))

        painter.restore()
        self._paint_wave = None
        painter.end()

    def _paint_base_content(self, painter: QPainter, width: float, height: float) -> None:
        width_progress = (width - IDLE_WIDTH) / float(EXPANDED_WIDTH - IDLE_WIDTH)
        expanded_alpha = _smoothstep((width_progress - 0.12) / 0.62)
        idle_alpha = 1.0 - expanded_alpha
        wave = self._paint_wave
        draw_panel = (
            self._mode is IslandMode.EXPANDED
            or expanded_alpha > 0.01
            or wave is not None
        )

        if draw_panel:
            painter.save()
            if wave is None:
                painter.setOpacity(painter.opacity() * expanded_alpha)
            if self._is_expanded_media():
                self._paint_media_panel(painter, width, height)
            else:
                self._paint_dashboard_panel(painter, width, height)
            painter.restore()

        if idle_alpha > 0.01:
            painter.save()
            painter.setOpacity(painter.opacity() * idle_alpha)
            self._paint_idle_content(painter, width, height)
            painter.restore()

    def _paint_idle_content(self, painter: QPainter, width: float, height: float) -> None:
        painter.setPen(PRIMARY_TEXT_COLOR)
        clock_font = _make_font(14, QFont.Weight.DemiBold)
        painter.setFont(clock_font)
        clock_rectangle = QRectF(13.0, 0.0, 62.0, height)
        painter.drawText(
            clock_rectangle,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._clock_display or time.strftime("%H:%M"),
        )

        if self._media.is_playing:
            self._paint_equalizer(painter, width - 30.0, height / 2.0)
        else:
            self._paint_status_dot(painter, width - 21.0, height / 2.0)

    def _equalizer_levels(self) -> Optional[tuple[float, float, float, float]]:
        """Готовые уровни полосок или None для процедурной синусоиды."""
        if self._reduced_motion:
            return (0.30, 0.62, 0.46, 0.22)
        if (
            self._audio_reactive_enabled
            and self._audio_levels is not None
            and len(self._audio_levels) == 4
        ):
            return tuple(float(value) for value in self._audio_levels)  # type: ignore[return-value]
        return None

    def _paint_equalizer(self, painter: QPainter, center_x: float, center_y: float) -> None:
        bar_width = 2.6
        gap = 3.1
        bar_count = 4
        total_width = bar_count * bar_width + (bar_count - 1) * gap
        start_x = center_x - total_width / 2.0
        levels = self._equalizer_levels()
        for index in range(bar_count):
            if levels is not None:
                normalized = levels[index]
            else:
                wave_one = math.sin(self._visual_phase * 5.5 + index * 1.15)
                wave_two = math.sin(self._visual_phase * 8.3 + index * 0.7 + 1.4)
                normalized = 0.35 + 0.35 * wave_one + 0.20 * wave_two
            normalized = max(0.0, min(1.0, normalized))
            bar_height = 4.0 + normalized * 10.5
            bar_rectangle = QRectF(
                start_x + index * (bar_width + gap),
                center_y - bar_height / 2.0,
                bar_width,
                bar_height,
            )
            gradient = QLinearGradient(
                bar_rectangle.topLeft(), bar_rectangle.bottomLeft()
            )
            gradient.setColorAt(0.0, self._media_accent_current)
            gradient.setColorAt(1.0, self._media_accent_current.lighter(135))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawRoundedRect(bar_rectangle, 1.3, 1.3)

    def _paint_status_dot(self, painter: QPainter, center_x: float, center_y: float) -> None:
        status_color = self._cpu_status_color()
        pulse = 0.55 + 0.45 * math.sin(self._visual_phase * 2.3)
        glow_radius = 7.0 + pulse * 1.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_color_with_alpha(status_color, int(28 + pulse * 22)))
        painter.drawEllipse(
            QPointF(center_x, center_y), glow_radius, glow_radius
        )
        painter.setBrush(status_color)
        painter.drawEllipse(QPointF(center_x, center_y), 3.5, 3.5)

    def _cpu_status_color(self) -> QColor:
        cpu_percent = self._system_stats.cpu_percent
        if cpu_percent < 65.0:
            return ACCENT_GREEN_COLOR
        if cpu_percent < 86.0:
            return ACCENT_AMBER_COLOR
        return ACCENT_RED_COLOR

    def _paint_media_panel(self, painter: QPainter, width: float, height: float) -> None:
        self._paint_media_glow(painter, width, height)

        # Обложка всплывает по волне и слегка «пружинит» при смене трека.
        alpha, offset = self._reveal_at(52.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(52.0 + offset, height / 2.0)
            pop = 0.93 + 0.07 * _ease_out_cubic(1.0 - self._artwork_pop)
            painter.scale(pop, pop)
            if self._artwork_pop > 0.0:
                painter.rotate(-0.04 * self._artwork_pop)
            self._paint_artwork(painter, QRectF(-38.0, -38.0, 76.0, 76.0))
            painter.restore()

        self._paint_media_text(painter, width, height)
        self._paint_media_controls(painter, width, height)
        self._paint_media_progress(painter, width, height)
        self._paint_discord_toggle(painter, width, height)

    def _paint_media_glow(self, painter: QPainter, width: float, height: float) -> None:
        glow_scale = 1.0
        if self._paint_wave is not None:
            glow_scale = _smoothstep(min(1.0, self._paint_wave.t * 2.4))
        if glow_scale <= 0.01:
            return
        accent = self._media_accent_current
        key = (accent.rgb(), int(round(width)), int(round(height)), 0)
        if self._glow_cache_key != key or self._glow_cache_brush is None:
            glow = QRadialGradient(
                QPointF(width * 0.34, height * 0.52), max(120.0, width * 0.55)
            )
            glow.setColorAt(0.0, _color_with_alpha(accent, 26))
            glow.setColorAt(0.55, _color_with_alpha(accent, 9))
            glow.setColorAt(1.0, _color_with_alpha(accent, 0))
            self._glow_cache_key = key
            self._glow_cache_brush = QBrush(glow)
        painter.save()
        if glow_scale < 0.999:
            painter.setOpacity(painter.opacity() * glow_scale)
        painter.fillRect(QRectF(0.0, 0.0, width, height), self._glow_cache_brush)
        painter.restore()

    def _paint_media_progress(
        self, painter: QPainter, width: float, height: float
    ) -> None:
        duration = max(0.0, self._media.duration_seconds)
        if duration <= 0.0:
            return
        track = QRectF(14.0, height - 8.0, max(20.0, width - 28.0), 3.0)
        self._progress_track_rectangle = track
        wave = self._paint_wave

        painter.save()
        if wave is not None:
            clip_half = wave.radius + 14.0
            painter.setClipRect(
                QRectF(width / 2.0 - clip_half, 0.0, clip_half * 2.0, height)
            )

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#25252C"))
        painter.drawRoundedRect(track, 1.5, 1.5)

        position = self._display_position_seconds()
        progress = max(0.0, min(1.0, position / duration))
        fill_width = track.width() * progress
        if fill_width > 1.0:
            fill_rectangle = QRectF(
                track.left(), track.top(), fill_width, track.height()
            )
            gradient = QLinearGradient(
                fill_rectangle.topLeft(), fill_rectangle.topRight()
            )
            gradient.setColorAt(0.0, self._media_accent_current)
            gradient.setColorAt(
                1.0, self._media_accent_current.lighter(135)
            )
            painter.setBrush(gradient)
            painter.drawRoundedRect(fill_rectangle, 1.5, 1.5)

        if (
            self._hovered_control == "media_progress"
            or self._progress_scrub_active
        ):
            handle_x = track.left() + track.width() * progress
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(
                QPen(_color_with_alpha(self._media_accent_current, 210), 1.5)
            )
            painter.drawEllipse(QPointF(handle_x, track.center().y()), 3.8, 3.8)
        painter.restore()

        if wave is None or wave.t > 0.62:
            self._progress_hit_rectangle = QRectF(
                6.0, height - 20.0, width - 12.0, 20.0
            )

    def _paint_artwork(self, painter: QPainter, rectangle: QRectF) -> None:
        painter.save()
        artwork_path = _rounded_path(rectangle, 12.0)
        painter.setClipPath(artwork_path)

        if self._artwork_pixmap is not None and not self._artwork_pixmap.isNull():
            painter.drawPixmap(rectangle.toRect(), self._artwork_pixmap)
        else:
            gradient = QLinearGradient(
                rectangle.topLeft(), rectangle.bottomRight()
            )
            accent = self._media_accent_current
            gradient.setColorAt(
                0.0, _mix_colors(accent, QColor("#0C0C0E"), 0.72)
            )
            gradient.setColorAt(
                0.55, _mix_colors(accent, QColor("#0C0C0E"), 0.84)
            )
            gradient.setColorAt(
                1.0, _mix_colors(accent, QColor("#0C0C0E"), 0.92)
            )
            painter.fillRect(rectangle, gradient)
            self._draw_music_note(
                painter,
                QRectF(
                    rectangle.center().x() - 17.0,
                    rectangle.center().y() - 19.0,
                    34.0,
                    38.0,
                ),
                accent,
            )

        if self._media.playback_status == "paused":
            painter.fillRect(rectangle, QColor(0, 0, 0, 105))
            self._draw_pause_icon(
                painter,
                QRectF(
                    rectangle.center().x() - 8.0,
                    rectangle.center().y() - 10.0,
                    16.0,
                    20.0,
                ),
                _color_with_alpha(PRIMARY_TEXT_COLOR, 225),
                bar_width=4.0,
            )
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                _color_with_alpha(self._media_accent_current, 65),
                1.0,
            )
        )
        painter.drawPath(_rounded_path(rectangle.adjusted(0.5, 0.5, -0.5, -0.5), 12.0))

    def _paint_media_text(self, painter: QPainter, width: float, height: float) -> None:
        text_left = 104.0
        text_right = width - 16.0
        available_width = max(40.0, text_right - text_left)
        title_width = self._title_width

        alpha, offset = self._reveal_at(185.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)

            if self._media.duration_seconds > 0.0:
                painter.setFont(_make_font(8, QFont.Weight.Medium))
                painter.setPen(TERTIARY_TEXT_COLOR)
                painter.drawText(
                    QRectF(text_left, 2.0, available_width, 12.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    f"{_format_time(self._display_position_seconds())} / "
                    f"{_format_time(self._media.duration_seconds)}",
                )

            title_font = _make_font(15, QFont.Weight.DemiBold)
            title_rectangle = QRectF(text_left, 16.0, available_width, 22.0)
            painter.save()
            painter.setClipRect(title_rectangle)
            painter.setFont(title_font)
            painter.setPen(PRIMARY_TEXT_COLOR)
            baseline_rectangle = QRectF(
                text_left,
                title_rectangle.top(),
                available_width,
                title_rectangle.height(),
            )
            if title_width > available_width:
                text_offset = (
                    0.0 if self._reduced_motion else self._marquee_offset_pixels
                )
                painter.drawText(
                    baseline_rectangle.translated(-text_offset, 0.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    self._media.display_title,
                )
                if text_offset > 0.0:
                    painter.drawText(
                        baseline_rectangle.translated(
                            title_width + 42.0 - text_offset, 0.0
                        ),
                        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                        self._media.display_title,
                    )
            else:
                painter.drawText(
                    baseline_rectangle,
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    self._media.display_title,
                )
            painter.restore()

            if title_width > available_width:
                fade_width = 24.0
                fade_gradient = QLinearGradient(
                    QPointF(text_right - fade_width, 0.0), QPointF(text_right, 0.0)
                )
                fade_gradient.setColorAt(
                    0.0, _color_with_alpha(QColor("#0F0F12"), 0)
                )
                fade_gradient.setColorAt(1.0, _color_with_alpha(QColor("#0F0F12"), 246))
                painter.fillRect(
                    QRectF(text_right - fade_width, 12.0, fade_width, 30.0),
                    fade_gradient,
                )

            artist_font = _make_font(11, QFont.Weight.Normal)
            elided_artist = _make_metrics(11, QFont.Weight.Normal).elidedText(
                self._media.display_artist,
                Qt.TextElideMode.ElideRight,
                available_width,
            )
            painter.setFont(artist_font)
            painter.setPen(SECONDARY_TEXT_COLOR)
            painter.drawText(
                QRectF(text_left, 38.0, available_width, 16.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided_artist,
            )
            painter.restore()

        # Оставляем справа место под кнопку Discord RPC.
        source_width = max(0.0, width - 54.0 - text_left)
        alpha, offset = self._reveal_at(292.0)
        if (
            self._media.source_application
            and source_width > 90.0
            and alpha > 0.002
        ):
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            source_font = _make_font(8, QFont.Weight.Medium)
            source_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.9)
            painter.setFont(source_font)
            painter.setPen(TERTIARY_TEXT_COLOR)
            elided_source = _make_metrics(8, QFont.Weight.Medium, 0.9).elidedText(
                self._media.source_application.upper(),
                Qt.TextElideMode.ElideRight,
                source_width,
            )
            painter.drawText(
                QRectF(text_left, 66.0, source_width, 14.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                elided_source,
            )
            painter.restore()

    def _paint_media_controls(
        self, painter: QPainter, width: float, height: float
    ) -> None:
        controls = (
            ("previous", QPointF(119.0, 78.0), 30.0),
            ("play_pause", QPointF(155.0, 78.0), 32.0),
            ("next", QPointF(191.0, 78.0), 30.0),
        )
        for control_name, center, size in controls:
            alpha, offset = self._reveal_at(center.x())
            if alpha <= 0.002:
                continue
            rectangle = QRectF(
                center.x() - size / 2.0,
                center.y() - size / 2.0,
                size,
                size,
            )
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            button_color = (
                self._media_accent_current
                if control_name == "play_pause"
                else PRIMARY_TEXT_COLOR
            )
            if self._hovered_control == control_name:
                if control_name == "play_pause":
                    painter.setBrush(
                        _color_with_alpha(self._media_accent_current, 40)
                    )
                else:
                    painter.setBrush(SURFACE_HOVER_COLOR)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(rectangle)

            if control_name == "previous":
                self._draw_previous_icon(painter, rectangle, button_color)
            elif control_name == "next":
                self._draw_next_icon(painter, rectangle, button_color)
            else:
                if self._media.is_playing:
                    self._draw_pause_icon(
                        painter,
                        rectangle.adjusted(9.0, 8.0, -9.0, -8.0),
                        button_color,
                        bar_width=3.2,
                    )
                else:
                    self._draw_play_icon(
                        painter,
                        rectangle.adjusted(10.0, 8.5, -8.0, -8.5),
                        button_color,
                    )
            painter.restore()
            if alpha > 0.55:
                self._media_control_rectangles[control_name] = rectangle

    def _discord_status_color(self) -> QColor:
        if not self._discord_presence_enabled:
            return QColor("#55555E")
        status = self._discord_presence_status
        if status == "connected":
            return ACCENT_GREEN_COLOR
        if status in ("connecting", "private"):
            return ACCENT_AMBER_COLOR
        return ACCENT_RED_COLOR

    def _paint_discord_toggle(
        self, painter: QPainter, width: float, height: float
    ) -> None:
        """Компактная кнопка включения/выключения Discord RPC."""
        size = 28.0
        rectangle = QRectF(width - 16.0 - size, 79.0, size, size)
        alpha, offset = self._reveal_at(width - 30.0)
        if alpha <= 0.002:
            return
        hovered = self._hovered_control == "discord_presence"

        painter.save()
        painter.setOpacity(painter.opacity() * alpha)
        painter.translate(offset, 0.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._discord_presence_enabled:
            background_alpha = 58 if hovered else 34
            border_alpha = 200 if hovered else 120
            painter.setBrush(
                _color_with_alpha(ACCENT_VIOLET_COLOR, background_alpha)
            )
            painter.setPen(
                QPen(_color_with_alpha(ACCENT_VIOLET_COLOR, border_alpha), 1.0)
            )
        else:
            painter.setBrush(
                SURFACE_HOVER_COLOR if hovered else SURFACE_COLOR
            )
            painter.setPen(QPen(_color_with_alpha(BORDER_COLOR, 235), 1.0))
        painter.drawEllipse(rectangle)

        font = _make_font(8, QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.4)
        painter.setFont(font)
        painter.setPen(
            PRIMARY_TEXT_COLOR
            if self._discord_presence_enabled
            else TERTIARY_TEXT_COLOR
        )
        painter.drawText(rectangle, Qt.AlignmentFlag.AlignCenter, "RPC")

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._discord_status_color())
        painter.drawEllipse(
            QPointF(rectangle.right() - 3.5, rectangle.bottom() - 3.5),
            2.4,
            2.4,
        )
        painter.restore()
        if alpha > 0.55:
            self._discord_toggle_rectangle = rectangle

    def _paint_dashboard_panel(self, painter: QPainter, width: float, height: float) -> None:
        cpu_center = QPointF(56.0, 49.0)
        ram_center = QPointF(130.0, 49.0)
        ring_radius = 23.0

        alpha, offset = self._reveal_at(cpu_center.x())
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            self._draw_progress_ring(
                painter,
                cpu_center,
                ring_radius,
                self._displayed_cpu,
                ACCENT_COLOR,
                "CPU",
            )
            self._draw_sparkline(
                painter,
                QRectF(cpu_center.x() - 29.0, 92.0, 58.0, 14.0),
                self._cpu_history,
                ACCENT_COLOR,
            )
            painter.restore()

        alpha, offset = self._reveal_at(ram_center.x())
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            self._draw_progress_ring(
                painter,
                ram_center,
                ring_radius,
                self._displayed_memory,
                ACCENT_VIOLET_COLOR,
                "RAM",
            )
            self._draw_sparkline(
                painter,
                QRectF(ram_center.x() - 29.0, 92.0, 58.0, 14.0),
                self._memory_history,
                ACCENT_VIOLET_COLOR,
            )
            painter.restore()

        divider_x = 191.0
        alpha, offset = self._reveal_at(divider_x)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            painter.setPen(QPen(BORDER_COLOR, 1.0))
            painter.drawLine(
                QPointF(divider_x, 17.0), QPointF(divider_x, height - 17.0)
            )
            painter.restore()

        drop_rectangle = QRectF(
            divider_x + 16.0,
            16.0,
            max(40.0, width - divider_x - 32.0),
            height - 32.0,
        )
        alpha, offset = self._reveal_at(drop_rectangle.center().x())
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            self._paint_drop_zone(painter, drop_rectangle)
            painter.restore()
            if alpha > 0.55:
                self._drop_zone_rectangle = drop_rectangle
            else:
                self._file_chip_rectangle = QRectF()
                self._clear_file_rectangle = QRectF()

    def _draw_progress_ring(
        self,
        painter: QPainter,
        center: QPointF,
        radius: float,
        percent: float,
        accent_color: QColor,
        caption: str,
    ) -> None:
        ring_rectangle = QRectF(
            center.x() - radius,
            center.y() - radius,
            radius * 2.0,
            radius * 2.0,
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                QColor("#25252B"),
                4.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawArc(ring_rectangle, 0, 360 * 16)

        clamped_percent = max(0.0, min(100.0, percent))
        if clamped_percent > 0.2:
            progress_pen = QPen(
                accent_color,
                4.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
            painter.setPen(progress_pen)
            painter.drawArc(
                ring_rectangle,
                90 * 16,
                -int(round(360.0 * 16.0 * clamped_percent / 100.0)),
            )

        painter.setPen(PRIMARY_TEXT_COLOR)
        painter.setFont(_make_font(11, QFont.Weight.DemiBold))
        painter.drawText(
            ring_rectangle.adjusted(0.0, -1.0, 0.0, -1.0),
            Qt.AlignmentFlag.AlignCenter,
            f"{int(round(clamped_percent))}%",
        )

        painter.setPen(TERTIARY_TEXT_COLOR)
        caption_font = _make_font(8, QFont.Weight.Medium)
        caption_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.1)
        painter.setFont(caption_font)
        painter.drawText(
            QRectF(center.x() - 34.0, center.y() + radius + 6.0, 68.0, 12.0),
            Qt.AlignmentFlag.AlignCenter,
            caption,
        )

    def _draw_sparkline(
        self,
        painter: QPainter,
        rectangle: QRectF,
        values: "deque[float]",
        color: QColor,
    ) -> None:
        if not values:
            return
        points = list(values)
        if len(points) == 1:
            points = [points[0], points[0]]

        painter.setPen(QPen(QColor("#24242B"), 1.0))
        painter.drawLine(
            QPointF(rectangle.left(), rectangle.bottom()),
            QPointF(rectangle.right(), rectangle.bottom()),
        )

        line_path = QPainterPath()
        for index, value in enumerate(points):
            x_coordinate = rectangle.left() + (
                rectangle.width() * index / max(1, len(points) - 1)
            )
            y_coordinate = rectangle.bottom() - (
                rectangle.height() * max(0.0, min(100.0, value)) / 100.0
            )
            if index == 0:
                line_path.moveTo(x_coordinate, y_coordinate)
            else:
                line_path.lineTo(x_coordinate, y_coordinate)

        fill_path = QPainterPath(line_path)
        fill_path.lineTo(rectangle.right(), rectangle.bottom())
        fill_path.lineTo(rectangle.left(), rectangle.bottom())
        fill_path.closeSubpath()
        fill_gradient = QLinearGradient(
            rectangle.topLeft(), rectangle.bottomLeft()
        )
        fill_gradient.setColorAt(0.0, _color_with_alpha(color, 44))
        fill_gradient.setColorAt(1.0, _color_with_alpha(color, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill_gradient)
        painter.drawPath(fill_path)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                _color_with_alpha(color, 205),
                1.3,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(line_path)

    def _paint_drop_zone(self, painter: QPainter, rectangle: QRectF) -> None:
        painter.setBrush(SURFACE_COLOR)
        border_color = (
            _color_with_alpha(ACCENT_COLOR, 190)
            if self._drag_hover_active
            else QColor("#2B2B31")
        )
        border_pen = QPen(border_color, 1.0, Qt.PenStyle.DashLine)
        border_pen.setDashPattern([3.0, 3.0])
        painter.setPen(border_pen)
        painter.drawRoundedRect(rectangle.adjusted(0.5, 0.5, -0.5, -0.5), 13.0, 13.0)

        if self._drop_file_path:
            self._paint_buffered_file(painter, rectangle)
            return

        glyph_size = 24.0
        glyph_rectangle = QRectF(
            rectangle.center().x() - glyph_size / 2.0,
            rectangle.top() + 10.0,
            glyph_size,
            glyph_size,
        )
        self._draw_drop_glyph(painter, glyph_rectangle, ACCENT_COLOR)

        painter.setFont(_make_font(10, QFont.Weight.DemiBold))
        painter.setPen(PRIMARY_TEXT_COLOR)
        painter.drawText(
            QRectF(
                rectangle.left() + 6.0,
                rectangle.top() + 40.0,
                rectangle.width() - 12.0,
                14.0,
            ),
            Qt.AlignmentFlag.AlignCenter,
            "Быстрый буфер",
        )
        painter.setFont(_make_font(8, QFont.Weight.Normal))
        painter.setPen(SECONDARY_TEXT_COLOR)
        painter.drawText(
            QRectF(
                rectangle.left() + 6.0,
                rectangle.top() + 56.0,
                rectangle.width() - 12.0,
                12.0,
            ),
            Qt.AlignmentFlag.AlignCenter,
            "Перетащите файл",
        )

    def _paint_buffered_file(self, painter: QPainter, rectangle: QRectF) -> None:
        file_path = Path(self._drop_file_path or "")
        file_name = file_path.name or "Файл"
        try:
            file_size = _format_binary_size(file_path.stat().st_size)
        except OSError:
            file_size = "размер недоступен"

        chip_rectangle = rectangle.adjusted(4.0, 4.0, -4.0, -4.0)
        self._file_chip_rectangle = chip_rectangle
        painter.setBrush(QColor("#17171C"))
        painter.setPen(QPen(QColor("#28282F"), 1.0))
        painter.drawRoundedRect(chip_rectangle, 10.0, 10.0)

        icon_rectangle = QRectF(
            chip_rectangle.left() + 11.0,
            chip_rectangle.top() + 14.0,
            25.0,
            27.0,
        )
        self._draw_file_glyph(painter, icon_rectangle, ACCENT_COLOR)

        text_left = icon_rectangle.right() + 9.0
        text_width = max(20.0, chip_rectangle.right() - text_left - 26.0)
        painter.setFont(_make_font(10, QFont.Weight.DemiBold))
        metrics = _make_metrics(10, QFont.Weight.DemiBold)
        elided_name = metrics.elidedText(
            file_name, Qt.TextElideMode.ElideMiddle, int(text_width)
        )
        painter.setPen(PRIMARY_TEXT_COLOR)
        painter.drawText(
            QRectF(text_left, chip_rectangle.top() + 12.0, text_width, 16.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_name,
        )

        painter.setFont(_make_font(8, QFont.Weight.Normal))
        painter.setPen(SECONDARY_TEXT_COLOR)
        painter.drawText(
            QRectF(text_left, chip_rectangle.top() + 30.0, text_width, 14.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            file_size,
        )

        painter.setFont(_make_font(8, QFont.Weight.Normal))
        painter.setPen(TERTIARY_TEXT_COLOR)
        painter.drawText(
            QRectF(
                chip_rectangle.left() + 8.0,
                chip_rectangle.bottom() - 16.0,
                chip_rectangle.width() - 16.0,
                12.0,
            ),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "перетащите наружу",
        )

        clear_center = QPointF(chip_rectangle.right() - 15.0, chip_rectangle.top() + 14.0)
        self._clear_file_rectangle = QRectF(
            clear_center.x() - 9.0, clear_center.y() - 9.0, 18.0, 18.0
        )
        if self._hovered_control == "buffer_clear":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(SURFACE_HOVER_COLOR)
            painter.drawEllipse(clear_center, 8.0, 8.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                PRIMARY_TEXT_COLOR
                if self._hovered_control == "buffer_clear"
                else SECONDARY_TEXT_COLOR,
                1.4,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(
            clear_center + QPointF(-3.2, -3.2),
            clear_center + QPointF(3.2, 3.2),
        )
        painter.drawLine(
            clear_center + QPointF(3.2, -3.2),
            clear_center + QPointF(-3.2, 3.2),
        )

    # ----- всплывающие уведомления ---------------------------------------
    def _paint_toast_content(self, painter: QPainter, width: float, height: float) -> None:
        if self._mode is IslandMode.VOLUME_TOAST:
            self._paint_volume_toast(painter, width, height)
        elif self._mode is IslandMode.USB_TOAST:
            self._paint_usb_toast(painter, width, height)

    def _paint_volume_toast(self, painter: QPainter, width: float, height: float) -> None:
        center_y = height / 2.0
        speaker_rectangle = QRectF(14.0, center_y - 10.0, 21.0, 20.0)
        icon_rectangle = speaker_rectangle.adjusted(-5.0, -5.0, 5.0, 5.0)
        alpha, offset = self._reveal_at(25.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            if self._hovered_control == "volume_mute":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(SURFACE_HOVER_COLOR)
                painter.drawEllipse(speaker_rectangle.center(), 14.0, 14.0)
            self._draw_speaker_icon(
                painter,
                speaker_rectangle,
                self._media_accent_current,
                self._volume_muted,
            )
            painter.restore()
            if alpha > 0.55:
                self._volume_icon_rectangle = icon_rectangle

        percent_rectangle = QRectF(width - 57.0, 0.0, 42.0, height)
        bar_left = 44.0
        bar_right = percent_rectangle.left() - 12.0
        bar_width = max(20.0, bar_right - bar_left)
        bar_rectangle = QRectF(bar_left, center_y - 2.0, bar_width, 4.0)
        self._volume_bar_bounds = (bar_left, bar_right)
        displayed_level = max(0.0, min(100.0, self._displayed_volume))
        wave = self._paint_wave

        painter.save()
        if wave is not None:
            clip_half = wave.radius + 12.0
            painter.setClipRect(
                QRectF(width / 2.0 - clip_half, 0.0, clip_half * 2.0, height)
            )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2A2A31"))
        painter.drawRoundedRect(bar_rectangle, 2.0, 2.0)

        fill_width = bar_width * displayed_level / 100.0
        if fill_width > 1.0:
            fill_rectangle = QRectF(bar_left, center_y - 2.0, fill_width, 4.0)
            if self._volume_muted:
                painter.setBrush(QColor("#54545C"))
            else:
                volume_gradient = QLinearGradient(
                    fill_rectangle.topLeft(), fill_rectangle.topRight()
                )
                volume_gradient.setColorAt(0.0, self._media_accent_current)
                volume_gradient.setColorAt(
                    1.0, self._media_accent_current.lighter(135)
                )
                painter.setBrush(volume_gradient)
            painter.drawRoundedRect(fill_rectangle, 2.0, 2.0)

        if (
            self._hovered_control == "volume_bar"
            or self._volume_scrub_active
        ):
            handle_x = bar_left + bar_width * displayed_level / 100.0
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(handle_x, center_y), 3.4, 3.4)
        painter.restore()

        if (wave is None or wave.t > 0.55) and bar_width > 20.0:
            self._volume_bar_rectangle = QRectF(
                bar_left - 6.0, center_y - 10.0, bar_width + 12.0, 20.0
            )

        alpha, offset = self._reveal_at(width - 36.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            painter.setFont(_make_font(11, QFont.Weight.DemiBold))
            painter.setPen(
                SECONDARY_TEXT_COLOR if self._volume_muted else PRIMARY_TEXT_COLOR
            )
            painter.drawText(
                percent_rectangle,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                f"{int(round(displayed_level))}%",
            )
            painter.restore()

    def _paint_usb_toast(self, painter: QPainter, width: float, height: float) -> None:
        event = self._usb_event
        connected = bool(event and event.connected)
        drive_letter = event.drive_letter if event else ""
        center_y = height / 2.0

        drive_rectangle = QRectF(14.0, center_y - 11.0, 22.0, 22.0)
        alpha, offset = self._reveal_at(25.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            self._draw_drive_glyph(
                painter,
                drive_rectangle,
                ACCENT_GREEN_COLOR if connected else SECONDARY_TEXT_COLOR,
            )
            painter.restore()

        button_rectangle = QRectF(width - 40.0, center_y - 14.0, 28.0, 28.0)
        text_left = 45.0
        text_right = button_rectangle.left() - 7.0 if connected else width - 14.0
        text_width = max(30.0, text_right - text_left)

        title = "Накопитель подключен" if connected else "Накопитель извлечён"
        if connected and event is not None:
            if event.total_bytes > 0:
                detail = f"{drive_letter}:  •  {_format_binary_size(event.total_bytes)}"
            else:
                detail = f"{drive_letter}:  •  съёмный диск"
        else:
            detail = f"{drive_letter}:  •  безопасно"

        alpha, offset = self._reveal_at(140.0)
        if alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            painter.setFont(_make_font(10, QFont.Weight.DemiBold))
            painter.setPen(PRIMARY_TEXT_COLOR)
            painter.drawText(
                QRectF(text_left, 7.0, text_width, 16.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                title,
            )

            painter.setFont(_make_font(8, QFont.Weight.Normal))
            painter.setPen(SECONDARY_TEXT_COLOR)
            elided_detail = _make_metrics(8, QFont.Weight.Normal).elidedText(
                detail, Qt.TextElideMode.ElideRight, int(text_width)
            )
            painter.drawText(
                QRectF(text_left, 23.0, text_width, 14.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided_detail,
            )
            painter.restore()

        alpha, offset = self._reveal_at(width - 26.0)
        if connected and alpha > 0.002:
            painter.save()
            painter.setOpacity(painter.opacity() * alpha)
            painter.translate(offset, 0.0)
            if self._hovered_control == "usb_open":
                painter.setBrush(SURFACE_HOVER_COLOR)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(button_rectangle)
            self._draw_folder_icon(
                painter,
                button_rectangle.adjusted(7.0, 7.0, -7.0, -7.0),
                ACCENT_COLOR,
            )
            painter.restore()
            if alpha > 0.55:
                self._usb_open_rectangle = button_rectangle

    # ----- векторные иконки ------------------------------------------------
    @staticmethod
    def _draw_play_icon(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        path = QPainterPath()
        path.moveTo(rectangle.left(), rectangle.top())
        path.lineTo(rectangle.right(), rectangle.center().y())
        path.lineTo(rectangle.left(), rectangle.bottom())
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)

    @staticmethod
    def _draw_pause_icon(
        painter: QPainter, rectangle: QRectF, color: QColor, bar_width: float = 3.0
    ) -> None:
        gap = max(2.0, rectangle.width() * 0.36)
        bar_height = rectangle.height()
        left_bar = QRectF(
            rectangle.center().x() - gap / 2.0 - bar_width,
            rectangle.top(),
            bar_width,
            bar_height,
        )
        right_bar = QRectF(
            rectangle.center().x() + gap / 2.0,
            rectangle.top(),
            bar_width,
            bar_height,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(left_bar, bar_width / 2.0, bar_width / 2.0)
        painter.drawRoundedRect(right_bar, bar_width / 2.0, bar_width / 2.0)

    def _draw_previous_icon(
        self, painter: QPainter, button_rectangle: QRectF, color: QColor
    ) -> None:
        painter.setPen(QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        bar_x = button_rectangle.center().x() - 7.0
        painter.drawLine(
            QPointF(bar_x, button_rectangle.center().y() - 6.0),
            QPointF(bar_x, button_rectangle.center().y() + 6.0),
        )
        path = QPainterPath()
        path.moveTo(bar_x + 3.0, button_rectangle.center().y())
        path.lineTo(bar_x + 12.0, button_rectangle.center().y() - 6.0)
        path.lineTo(bar_x + 12.0, button_rectangle.center().y() + 6.0)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)

    def _draw_next_icon(
        self, painter: QPainter, button_rectangle: QRectF, color: QColor
    ) -> None:
        painter.setPen(QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        bar_x = button_rectangle.center().x() + 7.0
        painter.drawLine(
            QPointF(bar_x, button_rectangle.center().y() - 6.0),
            QPointF(bar_x, button_rectangle.center().y() + 6.0),
        )
        path = QPainterPath()
        path.moveTo(bar_x - 3.0, button_rectangle.center().y())
        path.lineTo(bar_x - 12.0, button_rectangle.center().y() - 6.0)
        path.lineTo(bar_x - 12.0, button_rectangle.center().y() + 6.0)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)

    @staticmethod
    def _draw_music_note(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_color_with_alpha(color, 235))
        head_width = rectangle.width() * 0.44
        head_height = rectangle.height() * 0.27
        head_center = QPointF(
            rectangle.left() + rectangle.width() * 0.34,
            rectangle.bottom() - rectangle.height() * 0.18,
        )
        painter.drawEllipse(
            QRectF(
                head_center.x() - head_width / 2.0,
                head_center.y() - head_height / 2.0,
                head_width,
                head_height,
            )
        )
        stem_x = head_center.x() + head_width * 0.40
        stem_width = max(1.7, rectangle.width() * 0.055)
        stem_top = rectangle.top() + rectangle.height() * 0.12
        painter.drawRoundedRect(
            QRectF(
                stem_x,
                stem_top,
                stem_width,
                head_center.y() - stem_top,
            ),
            stem_width / 2.0,
            stem_width / 2.0,
        )
        flag_path = QPainterPath()
        flag_path.moveTo(stem_x + stem_width, stem_top + 1.0)
        flag_path.cubicTo(
            rectangle.right() - 1.0,
            stem_top + rectangle.height() * 0.10,
            rectangle.right() - 1.0,
            stem_top + rectangle.height() * 0.30,
            stem_x + stem_width,
            stem_top + rectangle.height() * 0.28,
        )
        flag_path.lineTo(stem_x + stem_width, stem_top + rectangle.height() * 0.20)
        flag_path.cubicTo(
            rectangle.right() - rectangle.width() * 0.24,
            stem_top + rectangle.height() * 0.22,
            rectangle.right() - rectangle.width() * 0.25,
            stem_top + rectangle.height() * 0.11,
            stem_x + stem_width,
            stem_top + rectangle.height() * 0.06,
        )
        flag_path.closeSubpath()
        painter.setBrush(_color_with_alpha(color, 185))
        painter.drawPath(flag_path)
        painter.restore()

    @staticmethod
    def _draw_drop_glyph(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        painter.save()
        painter.setBrush(_color_with_alpha(color, 22))
        painter.setPen(QPen(_color_with_alpha(color, 150), 1.2))
        painter.drawEllipse(rectangle.adjusted(0.5, 0.5, -0.5, -0.5))
        pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        center_x = rectangle.center().x()
        painter.drawLine(
            QPointF(center_x, rectangle.top() + 6.0),
            QPointF(center_x, rectangle.bottom() - 8.0),
        )
        painter.drawLine(
            QPointF(center_x - 4.0, rectangle.bottom() - 12.0),
            QPointF(center_x, rectangle.bottom() - 8.0),
        )
        painter.drawLine(
            QPointF(center_x + 4.0, rectangle.bottom() - 12.0),
            QPointF(center_x, rectangle.bottom() - 8.0),
        )
        painter.restore()

    @staticmethod
    def _draw_file_glyph(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        painter.save()
        path = QPainterPath()
        fold = min(7.0, rectangle.width() * 0.28)
        path.moveTo(rectangle.left(), rectangle.top())
        path.lineTo(rectangle.right() - fold, rectangle.top())
        path.lineTo(rectangle.right(), rectangle.top() + fold)
        path.lineTo(rectangle.right(), rectangle.bottom())
        path.lineTo(rectangle.left(), rectangle.bottom())
        path.closeSubpath()
        painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(_color_with_alpha(color, 28))
        painter.drawPath(path)
        painter.drawLine(
            QPointF(rectangle.right() - fold, rectangle.top()),
            QPointF(rectangle.right() - fold, rectangle.top() + fold),
        )
        painter.drawLine(
            QPointF(rectangle.right() - fold, rectangle.top() + fold),
            QPointF(rectangle.right(), rectangle.top() + fold),
        )
        painter.restore()

    @staticmethod
    def _draw_speaker_icon(
        painter: QPainter,
        rectangle: QRectF,
        color: QColor,
        muted: bool,
    ) -> None:
        painter.save()
        body_color = SECONDARY_TEXT_COLOR if muted else color
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(body_color)
        body = QPainterPath()
        body.moveTo(rectangle.left(), rectangle.center().y() - 3.0)
        body.lineTo(rectangle.left() + 4.0, rectangle.center().y() - 3.0)
        body.lineTo(rectangle.left() + 9.0, rectangle.top() + 3.0)
        body.lineTo(rectangle.left() + 9.0, rectangle.bottom() - 3.0)
        body.lineTo(rectangle.left() + 4.0, rectangle.center().y() + 3.0)
        body.lineTo(rectangle.left(), rectangle.center().y() + 3.0)
        body.closeSubpath()
        painter.drawPath(body)

        if muted:
            painter.setPen(
                QPen(body_color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )
            painter.drawLine(
                QPointF(rectangle.left() + 12.0, rectangle.center().y() - 4.0),
                QPointF(rectangle.left() + 18.0, rectangle.center().y() + 4.0),
            )
            painter.drawLine(
                QPointF(rectangle.left() + 18.0, rectangle.center().y() - 4.0),
                QPointF(rectangle.left() + 12.0, rectangle.center().y() + 4.0),
            )
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )
            painter.drawArc(
                QRectF(rectangle.left() + 8.0, center_rectangle_top(rectangle),
                       rectangle.width() * 0.55, rectangle.height() * 0.65),
                -55 * 16,
                110 * 16,
            )
            painter.drawArc(
                QRectF(rectangle.left() + 8.0, rectangle.top() + 2.0,
                       rectangle.width() * 0.9, rectangle.height() - 4.0),
                -55 * 16,
                110 * 16,
            )
        painter.restore()

    @staticmethod
    def _draw_drive_glyph(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        painter.save()
        body_width = rectangle.width() * 0.48
        body_left = rectangle.center().x() - body_width / 2.0
        body_top = rectangle.top() + rectangle.height() * 0.27
        body_rectangle = QRectF(
            body_left,
            body_top,
            body_width,
            rectangle.height() * 0.64,
        )
        painter.setPen(QPen(color, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(_color_with_alpha(color, 30))
        painter.drawRoundedRect(body_rectangle, 2.5, 2.5)
        connector = QRectF(
            rectangle.center().x() - rectangle.width() * 0.14,
            rectangle.top() + rectangle.height() * 0.11,
            rectangle.width() * 0.28,
            rectangle.height() * 0.18,
        )
        painter.setBrush(_color_with_alpha(color, 55))
        painter.drawRoundedRect(connector, 1.0, 1.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(
            QPointF(
                body_rectangle.center().x(),
                body_rectangle.bottom() - rectangle.height() * 0.15,
            ),
            1.6,
            1.6,
        )
        painter.restore()

    @staticmethod
    def _draw_folder_icon(painter: QPainter, rectangle: QRectF, color: QColor) -> None:
        painter.save()
        path = QPainterPath()
        path.moveTo(rectangle.left(), rectangle.top() + rectangle.height() * 0.26)
        path.lineTo(
            rectangle.left() + rectangle.width() * 0.40,
            rectangle.top() + rectangle.height() * 0.26,
        )
        path.lineTo(
            rectangle.left() + rectangle.width() * 0.52,
            rectangle.top() + rectangle.height() * 0.10,
        )
        path.lineTo(rectangle.right(), rectangle.top() + rectangle.height() * 0.10)
        path.lineTo(rectangle.right(), rectangle.bottom())
        path.lineTo(rectangle.left(), rectangle.bottom())
        path.closeSubpath()
        painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(_color_with_alpha(color, 34))
        painter.drawPath(path)
        painter.restore()


def center_rectangle_top(rectangle: QRectF) -> float:
    return rectangle.center().y() - rectangle.height() * 0.325

