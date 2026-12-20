"""Smart Island — умный док-остров для Windows 10/11.

Точка входа приложения: создаёт QApplication, системный трей, окно-капсулу
и запускает фоновые мониторы. Полностью работает без внешних файлов ресурсов.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QLockFile, QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from app_state import load_state
from audio_reactive import AudioReactiveMonitor
from discord_presence import DiscordPresenceController
from island_widget import (
    ACCENT_BLUE_COLOR,
    ACCENT_COLOR,
    GLOBAL_HOTKEY_ID,
    HOTKEY_DESCRIPTION,
    IslandWindow,
)
from system_monitors import FullscreenState, MonitorHub, UsbDriveEvent


LOGGER = logging.getLogger(__name__)
NULL_STREAM_HANDLES = []
APPLICATION_USER_MODEL_ID = "SmartIsland.Desktop.2.0"
APPLICATION_DISPLAY_NAME = "DOROGOY ISLAND"
REGISTRY_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
REGISTRY_VALUE_NAME = "SmartIsland"


# ---------------------------------------------------------------------------
# Пути, логирование и защита от скрытого stdout
# ---------------------------------------------------------------------------

def get_resource_path(relative_path: str) -> str:
    """Возвращает путь к ресурсу и в исходниках, и внутри PyInstaller --onefile."""
    bundled_root = getattr(sys, "_MEIPASS", None)
    if bundled_root:
        base_path = bundled_root
    else:
        base_path = os.path.abspath(os.path.dirname(__file__))
    return os.path.join(base_path, relative_path)


def ensure_standard_streams() -> None:
    """В режиме --noconsole sys.stdout и sys.stderr могут быть None."""
    for stream_name in ("stdout", "stderr"):
        if getattr(sys, stream_name, None) is None:
            try:
                null_stream = open(os.devnull, "w", encoding="utf-8")
                NULL_STREAM_HANDLES.append(null_stream)
                setattr(sys, stream_name, null_stream)
            except OSError:
                pass


def _application_data_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base_directory = Path(local_app_data)
    else:
        base_directory = Path(tempfile.gettempdir())
    return base_directory / "SmartIsland"


def configure_logging() -> Path:
    """Пишет журнал в %LOCALAPPDATA%\\SmartIsland\\smart_island.log."""
    log_directory = _application_data_directory()
    try:
        log_directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_directory = Path(tempfile.gettempdir()) / "SmartIsland"
        log_directory.mkdir(parents=True, exist_ok=True)

    log_file = log_directory / "smart_island.log"
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for existing_handler in list(root_logger.handlers):
        root_logger.removeHandler(existing_handler)
        existing_handler.close()

    try:
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=1_500_000,
            backupCount=2,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)
    except OSError:
        pass

    if sys.stderr is not None and not getattr(sys, "frozen", False):
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    logging.captureWarnings(True)
    return log_file


def install_exception_hooks() -> None:
    def handle_unhandled_exception(exception_type, exception_value, traceback_object):
        if exception_type is KeyboardInterrupt:
            return
        text = "".join(
            traceback.format_exception(exception_type, exception_value, traceback_object)
        )
        LOGGER.critical("Необработанное исключение:\n%s", text)

    sys.excepthook = handle_unhandled_exception

    def handle_thread_exception(arguments: threading.ExceptHookArgs) -> None:
        text = "".join(
            traceback.format_exception(
                arguments.exc_type, arguments.exc_value, arguments.exc_traceback
            )
        )
        LOGGER.critical("Необработанное исключение в потоке %s:\n%s", arguments.thread.name, text)

    threading.excepthook = handle_thread_exception


def enable_windows_app_identity() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APPLICATION_USER_MODEL_ID
        )
    except Exception:
        LOGGER.debug("Не удалось установить AppUserModelID", exc_info=True)


# ---------------------------------------------------------------------------
# Один экземпляр приложения
# ---------------------------------------------------------------------------

class SingleInstanceGuard:
    """Не позволяет запустить две копии острова одновременно."""

    def __init__(self) -> None:
        lock_directory = _application_data_directory()
        try:
            lock_directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            lock_directory = Path(tempfile.gettempdir())
        self._lock_file = QLockFile(str(lock_directory / "smart_island.instance.lock"))
        self._lock_file.setStaleLockTime(5000)
        self._is_locked = False

    def acquire(self, timeout_seconds: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if self._lock_file.tryLock(150):
                self._is_locked = True
                return True
            time.sleep(0.10)
        return False

    def release(self) -> None:
        if self._is_locked:
            self._lock_file.unlock()
            self._is_locked = False


# ---------------------------------------------------------------------------
# Автозагрузка через реестр HKCU
# ---------------------------------------------------------------------------

class AutostartManager:
    """Управляет записью приложения в HKCU\\...\\CurrentVersion\\Run."""

    def startup_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}"'
        script_path = Path(__file__).resolve()
        pythonw_path = Path(sys.executable).with_name("pythonw.exe")
        interpreter = pythonw_path if pythonw_path.exists() else Path(sys.executable)
        return f'"{interpreter}" "{script_path}"'

    def is_enabled(self) -> bool:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                REGISTRY_RUN_KEY,
                0,
                winreg.KEY_QUERY_VALUE,
            ) as key:
                value, value_type = winreg.QueryValueEx(key, REGISTRY_VALUE_NAME)
                return bool(value) and value_type in (
                    winreg.REG_SZ,
                    winreg.REG_EXPAND_SZ,
                )
        except FileNotFoundError:
            return False
        except OSError:
            LOGGER.warning("Не удалось прочитать ключ автозагрузки", exc_info=True)
            return False

    def set_enabled(self, enabled: bool) -> bool:
        if enabled:
            return self._write_registry_entry()
        return self._remove_registry_entry()

    def _write_registry_entry(self) -> bool:
        try:
            import winreg

            command = self.startup_command()
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER,
                REGISTRY_RUN_KEY,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(
                    key, REGISTRY_VALUE_NAME, 0, winreg.REG_SZ, command
                )
            LOGGER.info("Автозагрузка включена: %s", command)
            return True
        except OSError:
            LOGGER.exception("Не удалось включить автозагрузку")
            return False

    def _remove_registry_entry(self) -> bool:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                REGISTRY_RUN_KEY,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.DeleteValue(key, REGISTRY_VALUE_NAME)
            LOGGER.info("Автозагрузка отключена")
            return True
        except FileNotFoundError:
            return True
        except OSError:
            LOGGER.exception("Не удалось отключить автозагрузку")
            return False


# ---------------------------------------------------------------------------
# Программно нарисованная иконка
# ---------------------------------------------------------------------------

def create_island_icon_pixmap(pixel_size: int) -> QPixmap:
    """Рисует иконку капсулы с эквалайзером без внешних .ico файлов."""
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    scale = pixel_size / 64.0
    capsule_rectangle = (
        4.0 * scale,
        19.0 * scale,
        56.0 * scale,
        26.0 * scale,
    )
    painter.setPen(QPen(QColor("#2C2C33"), max(1.0, 1.5 * scale)))
    painter.setBrush(QColor("#0C0C0E"))
    painter.drawRoundedRect(
        int(capsule_rectangle[0]),
        int(capsule_rectangle[1]),
        int(capsule_rectangle[2]),
        int(capsule_rectangle[3]),
        int(13 * scale),
        int(13 * scale),
    )

    bar_heights = (8.0, 15.0, 11.0, 6.0)
    bar_width = max(1.4, 2.6 * scale)
    gap = max(1.2, 3.0 * scale)
    total_width = len(bar_heights) * bar_width + (len(bar_heights) - 1) * gap
    start_x = 32.0 * scale - total_width / 2.0
    center_y = 32.0 * scale
    for index, bar_height in enumerate(bar_heights):
        scaled_height = bar_height * scale
        bar_rectangle = (
            start_x + index * (bar_width + gap),
            center_y - scaled_height / 2.0,
            bar_width,
            scaled_height,
        )
        gradient = QLinearGradient(
            int(bar_rectangle[0]),
            int(bar_rectangle[1]),
            int(bar_rectangle[0]),
            int(bar_rectangle[1] + bar_rectangle[3]),
        )
        gradient.setColorAt(0.0, ACCENT_COLOR)
        gradient.setColorAt(1.0, ACCENT_BLUE_COLOR)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(
            int(bar_rectangle[0]),
            int(bar_rectangle[1]),
            max(1, int(bar_rectangle[2])),
            max(1, int(bar_rectangle[3])),
            max(1, int(bar_width / 2.0)),
            max(1, int(bar_width / 2.0)),
        )
    painter.end()
    return pixmap


def create_island_icon() -> QIcon:
    icon = QIcon()
    for pixel_size in (16, 20, 24, 32, 48, 64, 128):
        icon.addPixmap(create_island_icon_pixmap(pixel_size))
    return icon


# ---------------------------------------------------------------------------
# Системный трей
# ---------------------------------------------------------------------------

class SystemTrayController(QObject):
    toggle_visibility_requested = pyqtSignal()
    restart_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    discord_presence_toggled = pyqtSignal(bool)
    reduced_motion_toggled = pyqtSignal(bool)
    audio_reactive_toggled = pyqtSignal(bool)

    def __init__(
        self,
        application: QApplication,
        autostart_manager: AutostartManager,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._application = application
        self._autostart_manager = autostart_manager
        self._paused = False
        self._reduced_motion = False
        self._audio_reactive = True
        self._icon = create_island_icon()

        self._tray_icon = QSystemTrayIcon(self._icon, application)
        self._tray_icon.setToolTip(APPLICATION_DISPLAY_NAME)

        self._menu = QMenu()
        self._toggle_action = QAction("Пауза / Скрыть остров", self._menu)
        self._autostart_action = QAction("Автозагрузка с Windows", self._menu)
        self._autostart_action.setCheckable(True)
        self._reduced_motion_action = QAction("Уменьшить движение", self._menu)
        self._reduced_motion_action.setCheckable(True)
        self._audio_reactive_action = QAction("Эквалайзер под музыку", self._menu)
        self._audio_reactive_action.setCheckable(True)
        self._hotkey_action = QAction(
            f"Горячая клавиша: {HOTKEY_DESCRIPTION}", self._menu
        )
        self._hotkey_action.setEnabled(False)
        self._discord_action = QAction("Discord Rich Presence", self._menu)
        self._discord_action.setCheckable(True)
        self._discord_status_action = QAction(
            "Discord: подключение…", self._menu
        )
        self._discord_status_action.setEnabled(False)
        self._restart_action = QAction("Перезапустить", self._menu)
        self._quit_action = QAction("Выход", self._menu)

        self._menu.addAction(self._toggle_action)
        self._menu.addAction(self._autostart_action)
        self._menu.addAction(self._reduced_motion_action)
        self._menu.addAction(self._audio_reactive_action)
        self._menu.addAction(self._hotkey_action)
        self._menu.addAction(self._discord_action)
        self._menu.addAction(self._discord_status_action)
        self._menu.addSeparator()
        self._menu.addAction(self._restart_action)
        self._menu.addAction(self._quit_action)

        self._toggle_action.triggered.connect(self.toggle_visibility_requested)
        self._restart_action.triggered.connect(self.restart_requested)
        self._quit_action.triggered.connect(self.quit_requested)
        self._autostart_action.triggered.connect(self._on_autostart_toggled)
        self._reduced_motion_action.toggled.connect(self.reduced_motion_toggled)
        self._audio_reactive_action.toggled.connect(self.audio_reactive_toggled)
        self._discord_action.toggled.connect(self.discord_presence_toggled)
        self._menu.aboutToShow.connect(self._refresh_menu_state)
        self._tray_icon.activated.connect(self._on_tray_activated)
        self._tray_icon.setContextMenu(self._menu)

    @property
    def icon(self) -> QIcon:
        return self._icon

    def show(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_icon.show()
        else:
            LOGGER.warning("Системный трей недоступен")

    def hide(self) -> None:
        self._tray_icon.hide()

    def set_island_paused(self, is_paused: bool) -> None:
        self._paused = is_paused
        self._toggle_action.setText(
            "Показать остров" if is_paused else "Пауза / Скрыть остров"
        )

    def set_hotkey_available(self, is_available: bool) -> None:
        self._hotkey_action.setText(
            f"Горячая клавиша: {HOTKEY_DESCRIPTION}"
            if is_available
            else "Горячая клавиша недоступна"
        )

    def set_reduced_motion(self, is_enabled: bool) -> None:
        self._reduced_motion = bool(is_enabled)
        self._reduced_motion_action.blockSignals(True)
        self._reduced_motion_action.setChecked(self._reduced_motion)
        self._reduced_motion_action.blockSignals(False)

    def set_audio_reactive(self, is_enabled: bool) -> None:
        self._audio_reactive = bool(is_enabled)
        self._audio_reactive_action.blockSignals(True)
        self._audio_reactive_action.setChecked(self._audio_reactive)
        self._audio_reactive_action.blockSignals(False)

    def set_discord_enabled(self, is_enabled: bool) -> None:
        self._discord_action.blockSignals(True)
        self._discord_action.setChecked(is_enabled)
        self._discord_action.blockSignals(False)

    def set_discord_status(self, status: str) -> None:
        labels = {
            "connecting": "Discord: подключение…",
            "connected": "Discord: подключено",
            "disconnected": "Discord: не найден",
            "disabled": "Discord RPC: выключено",
            "private": "Discord RPC: приватный режим",
            "unavailable": "Discord RPC недоступен",
        }
        self._discord_status_action.setText(
            labels.get(status, "Discord RPC")
        )

    def show_context_menu(self) -> None:
        self._refresh_menu_state()
        self._menu.popup(QCursor.pos())

    def _refresh_menu_state(self) -> None:
        self._autostart_action.blockSignals(True)
        self._autostart_action.setChecked(self._autostart_manager.is_enabled())
        self._autostart_action.blockSignals(False)
        self._reduced_motion_action.blockSignals(True)
        self._reduced_motion_action.setChecked(self._reduced_motion)
        self._reduced_motion_action.blockSignals(False)
        self._audio_reactive_action.blockSignals(True)
        self._audio_reactive_action.setChecked(self._audio_reactive)
        self._audio_reactive_action.blockSignals(False)
        self._toggle_action.setText(
            "Показать остров" if self._paused else "Пауза / Скрыть остров"
        )

    def _on_autostart_toggled(self, checked: bool) -> None:
        success = self._autostart_manager.set_enabled(checked)
        if not success:
            self._autostart_action.blockSignals(True)
            self._autostart_action.setChecked(not checked)
            self._autostart_action.blockSignals(False)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_visibility_requested.emit()


# ---------------------------------------------------------------------------
# Координатор приложения
# ---------------------------------------------------------------------------

class SmartIslandController(QObject):
    """Связывает окно, трей и фоновые мониторы."""

    def __init__(self, application: QApplication) -> None:
        super().__init__(application)
        self._application = application
        self._paused = False
        self._shutting_down = False
        self._hotkey_registered = False
        self._hotkey_hwnd: Optional[int] = None
        self._autostart_manager = AutostartManager()
        self._island_window = IslandWindow()
        self._tray_controller = SystemTrayController(
            application, self._autostart_manager, self
        )
        self._monitor_hub = MonitorHub(self)
        self._discord_presence = DiscordPresenceController(self)
        self._audio_monitor = AudioReactiveMonitor(self)
        self._connect_signals()
        self._sync_discord_state()
        self._tray_controller.set_reduced_motion(self._island_window.reduced_motion)
        self._tray_controller.set_audio_reactive(
            self._island_window.audio_reactive_enabled
        )

    @property
    def island_window(self) -> IslandWindow:
        return self._island_window

    @property
    def tray_controller(self) -> SystemTrayController:
        return self._tray_controller

    def start(self) -> None:
        self._application.setWindowIcon(self._tray_controller.icon)
        self._tray_controller.show()
        self._monitor_hub.start_all()
        self._discord_presence.start()
        if self._island_window.audio_reactive_enabled:
            self._audio_monitor.start()
        self._island_window.present()
        self._register_global_hotkey()
        self._tray_controller.set_island_paused(False)
        LOGGER.info("Smart Island запущен")

    def _connect_signals(self) -> None:
        hub = self._monitor_hub
        island = self._island_window

        hub.media_monitor.snapshot_changed.connect(island.apply_media_snapshot)
        hub.media_monitor.snapshot_changed.connect(
            self._discord_presence.submit_snapshot
        )
        hub.volume_monitor.snapshot_changed.connect(island.apply_volume_snapshot)
        hub.system_stats_monitor.snapshot_changed.connect(island.apply_system_stats)
        hub.usb_monitor.drive_event.connect(self._handle_usb_event)
        hub.fullscreen_monitor.fullscreen_changed.connect(self._handle_fullscreen_state)

        island.media_control_requested.connect(hub.media_monitor.submit_command)
        island.media_seek_requested.connect(hub.media_monitor.submit_seek)
        island.volume_change_requested.connect(
            hub.volume_monitor.set_volume_percent
        )
        island.volume_mute_requested.connect(hub.volume_monitor.toggle_mute)
        island.open_drive_requested.connect(self._open_drive)
        island.context_menu_requested.connect(self._tray_controller.show_context_menu)
        island.hotkey_pressed.connect(self.toggle_pause)
        island.discord_presence_toggle_requested.connect(
            self.toggle_discord_presence
        )

        tray = self._tray_controller
        tray.toggle_visibility_requested.connect(self.toggle_pause)
        tray.restart_requested.connect(self.restart_application)
        tray.quit_requested.connect(self._application.quit)
        tray.discord_presence_toggled.connect(
            self.set_discord_presence_enabled
        )
        tray.reduced_motion_toggled.connect(self._handle_reduced_motion_toggled)
        tray.audio_reactive_toggled.connect(self._handle_audio_reactive_toggled)
        self._discord_presence.status_changed.connect(
            self._handle_discord_status
        )

        self._audio_monitor.levels_changed.connect(
            island.apply_audio_levels
        )
        self._audio_monitor.availability_changed.connect(
            island.set_audio_reactive_available
        )

        self._application.aboutToQuit.connect(self.shutdown)

    def _sync_discord_state(self) -> None:
        enabled = self._discord_presence.enabled
        status = self._discord_presence.status or (
            "connecting" if enabled else "disabled"
        )
        self._tray_controller.set_discord_enabled(enabled)
        self._tray_controller.set_discord_status(status)
        self._island_window.set_discord_presence_state(enabled, status)

    def set_discord_presence_enabled(self, enabled: bool) -> None:
        self._discord_presence.set_enabled(bool(enabled))
        self._sync_discord_state()

    def toggle_discord_presence(self) -> None:
        self.set_discord_presence_enabled(not self._discord_presence.enabled)

    def _handle_discord_status(self, status: str) -> None:
        self._tray_controller.set_discord_status(status)
        self._island_window.set_discord_presence_state(
            self._discord_presence.enabled, status
        )

    def _handle_reduced_motion_toggled(self, enabled: bool) -> None:
        self._island_window.set_reduced_motion(bool(enabled), persist=True)
        self._tray_controller.set_reduced_motion(
            self._island_window.reduced_motion
        )

    def _handle_audio_reactive_toggled(self, enabled: bool) -> None:
        self._island_window.set_audio_reactive_enabled(bool(enabled), persist=True)
        enabled = self._island_window.audio_reactive_enabled
        self._tray_controller.set_audio_reactive(enabled)
        if enabled:
            if not self._audio_monitor.isRunning():
                self._audio_monitor.start()
        else:
            self._audio_monitor.stop()
            self._island_window.apply_audio_levels(None)
            self._island_window.set_audio_reactive_available(False)

    def _register_global_hotkey(self) -> None:
        if self._hotkey_registered:
            return
        try:
            hwnd = int(self._island_window.winId())
            modifiers = 0x0001 | 0x0002  # MOD_ALT | MOD_CONTROL
            virtual_key = 0x20  # VK_SPACE
            success = ctypes.windll.user32.RegisterHotKey(
                hwnd, GLOBAL_HOTKEY_ID, modifiers, virtual_key
            )
            if success:
                self._hotkey_registered = True
                self._hotkey_hwnd = hwnd
                self._tray_controller.set_hotkey_available(True)
                LOGGER.info("Глобальная горячая клавиша зарегистрирована: %s", HOTKEY_DESCRIPTION)
            else:
                error_code = ctypes.windll.kernel32.GetLastError()
                self._tray_controller.set_hotkey_available(False)
                LOGGER.warning(
                    "Не удалось зарегистрировать горячую клавишу %s (код %s)",
                    HOTKEY_DESCRIPTION,
                    error_code,
                )
        except Exception:
            self._tray_controller.set_hotkey_available(False)
            LOGGER.exception("Ошибка регистрации глобальной горячей клавиши")

    def _unregister_global_hotkey(self) -> None:
        if not self._hotkey_registered or not self._hotkey_hwnd:
            return
        try:
            ctypes.windll.user32.UnregisterHotKey(
                self._hotkey_hwnd, GLOBAL_HOTKEY_ID
            )
            LOGGER.info("Глобальная горячая клавиша отключена")
        except Exception:
            LOGGER.debug("Не удалось снять горячую клавишу", exc_info=True)
        finally:
            self._hotkey_registered = False
            self._hotkey_hwnd = None

    def toggle_pause(self) -> None:
        self._paused = not self._paused
        self._island_window.set_suspended(self._paused)
        self._tray_controller.set_island_paused(self._paused)
        LOGGER.info("Остров %s", "скрыт пользователем" if self._paused else "показан")

    def _handle_volume_ignored(self, snapshot) -> None:
        # Зарезервировано для расширенной логики; окно обрабатывает громкость само.
        return

    def _handle_usb_event(self, event: UsbDriveEvent) -> None:
        self._island_window.apply_usb_event(event)

    def _handle_fullscreen_state(self, state: FullscreenState) -> None:
        self._island_window.set_fullscreen_active(state.is_fullscreen)
        if state.is_fullscreen:
            LOGGER.info(
                "Полноэкранный режим: %s (%s)",
                state.window_title or "без названия",
                state.process_name or "неизвестный процесс",
            )

    def _open_drive(self, path: str) -> None:
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError:
            try:
                subprocess.Popen(
                    ["explorer.exe", path],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                LOGGER.exception("Не удалось открыть накопитель %s", path)

    def restart_application(self) -> None:
        program, arguments = self._build_restart_command()
        try:
            subprocess.Popen(
                [program, *arguments],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
            )
        except OSError:
            LOGGER.exception("Не удалось перезапустить приложение")
            return
        LOGGER.info("Перезапуск приложения")
        self._application.quit()

    def _build_restart_command(self) -> tuple[str, list[str]]:
        if getattr(sys, "frozen", False):
            return sys.executable, []
        script_path = str(Path(__file__).resolve())
        pythonw_path = Path(sys.executable).with_name("pythonw.exe")
        interpreter = str(pythonw_path) if pythonw_path.exists() else sys.executable
        return interpreter, [script_path]

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        LOGGER.info("Завершение работы Smart Island")
        self._unregister_global_hotkey()
        self._discord_presence.stop()
        self._audio_monitor.stop()
        self._tray_controller.hide()
        self._monitor_hub.stop_all()
        self._island_window.close()


def _apply_application_style(application: QApplication) -> None:
    application.setStyle("Fusion")
    application.setStyleSheet(
        """
        QMenu {
            background-color: #111114;
            color: #F5F5F7;
            border: 1px solid #2A2A30;
            border-radius: 9px;
            padding: 6px;
        }
        QMenu::item {
            background-color: transparent;
            padding: 7px 26px 7px 18px;
            border-radius: 5px;
            margin: 1px 4px;
        }
        QMenu::item:selected {
            background-color: #24242A;
        }
        QMenu::separator {
            height: 1px;
            background-color: #2A2A30;
            margin: 5px 10px;
        }
        """
    )


def main() -> int:
    ensure_standard_streams()
    log_file = configure_logging()
    install_exception_hooks()
    enable_windows_app_identity()

    LOGGER.info("Запуск Smart Island. Журнал: %s", log_file)
    LOGGER.info(
        "frozen=%s, executable=%s", getattr(sys, "frozen", False), sys.executable
    )

    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    application = QApplication(sys.argv)
    application.setApplicationName("DOROGOY ISLAND")
    application.setApplicationDisplayName(APPLICATION_DISPLAY_NAME)
    application.setQuitOnLastWindowClosed(False)
    _apply_application_style(application)

    optional_icon_path = get_resource_path("smart_island.ico")
    if os.path.isfile(optional_icon_path):
        application.setWindowIcon(QIcon(optional_icon_path))

    instance_guard = SingleInstanceGuard()
    if not instance_guard.acquire():
        LOGGER.warning("Smart Island уже запущен; второй экземпляр закрывается")
        return 0

    controller = SmartIslandController(application)
    controller.start()
    try:
        return application.exec()
    finally:
        controller.shutdown()
        instance_guard.release()
        LOGGER.info("Приложение завершено")


if __name__ == "__main__":
    sys.exit(main())
