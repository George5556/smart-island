"""Фоновые мониторы системы для приложения Smart Island.

Все обращения к COM, WinRT и psutil выполняются в отдельных QThread,
чтобы графический интерфейс никогда не блокировался.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import logging
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

import psutil
from PyQt6.QtCore import QThread, pyqtSignal

try:
    import comtypes
except ImportError:  # pragma: no cover - приложение останется работоспособным
    comtypes = None

try:
    import pythoncom
    from pycaw.callbacks import AudioEndpointVolumeCallback
    from pycaw.pycaw import AudioUtilities
except ImportError:  # pragma: no cover
    pythoncom = None
    AudioEndpointVolumeCallback = None
    AudioUtilities = None

try:
    import win32api
    import win32con
    import win32file
    import win32gui
    import win32process
except ImportError:  # pragma: no cover
    win32api = None
    win32con = None
    win32file = None
    win32gui = None
    win32process = None


LOGGER = logging.getLogger(__name__)

PLAYING_STATUSES = {"playing"}
ACTIVE_STATUSES = {"playing", "paused"}


# ---------------------------------------------------------------------------
# Снимки состояния
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MediaSnapshot:
    """Неизменяемый снимок текущего медиасеанса Windows."""

    is_available: bool = False
    title: str = ""
    artist: str = ""
    album: str = ""
    source_application: str = ""
    playback_status: str = "stopped"
    artwork_key: str = ""
    artwork_bytes: Optional[bytes] = None
    position_seconds: float = 0.0
    duration_seconds: float = 0.0
    is_private: bool = False

    @property
    def is_playing(self) -> bool:
        return self.is_available and self.playback_status in PLAYING_STATUSES

    @property
    def is_active(self) -> bool:
        return self.is_available and self.playback_status in ACTIVE_STATUSES

    @property
    def display_title(self) -> str:
        return self.title.strip() or "Без названия"

    @property
    def display_artist(self) -> str:
        return self.artist.strip() or "Неизвестный исполнитель"


@dataclass(frozen=True)
class VolumeSnapshot:
    """Снимок громкости системного аудиовыхода."""

    level_percent: int = 0
    muted: bool = False
    direction: str = "unchanged"
    is_initial: bool = False
    is_available: bool = True


@dataclass(frozen=True)
class SystemStatsSnapshot:
    """Нагрузка процессора и оперативной памяти."""

    cpu_percent: float = 0.0
    memory_percent: float = 0.0
    memory_used_gigabytes: float = 0.0
    memory_total_gigabytes: float = 0.0
    logical_cores: int = 0


@dataclass(frozen=True)
class UsbDriveEvent:
    """Событие подключения или извлечения съёмного накопителя."""

    connected: bool
    drive_letter: str
    volume_label: str = ""
    total_bytes: int = 0
    free_bytes: int = 0


@dataclass(frozen=True)
class FullscreenState:
    """Признак того, что активное окно занимает весь экран."""

    is_fullscreen: bool = False
    window_title: str = ""
    process_name: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

_MEDIA_SOURCE_NAMES = (
    ("spotify", "Spotify"),
    ("yandex", "Яндекс Музыка"),
    ("music.yandex", "Яндекс Музыка"),
    ("msedge", "Microsoft Edge"),
    ("chrome", "Google Chrome"),
    ("firefox", "Mozilla Firefox"),
    # Windows отдаёт для Firefox не имя, а числовой AppUserModelID.
    ("308046b0af4a39cb", "Mozilla Firefox"),
    ("opera", "Opera"),
    ("vivaldi", "Vivaldi"),
    ("brave", "Brave"),
    ("wmplayer", "Media Player"),
    ("mediaplayer", "Media Player"),
    ("zune", "Media Player"),
    ("aimp", "AIMP"),
    ("foobar", "foobar2000"),
    ("telegram", "Telegram"),
    ("spotifyab", "Spotify"),
)

# Признаки приватного режима в AUMID или заголовке окна браузера.
_PRIVATE_BROWSING_HINTS = (
    "privatebrowsingaumid",
    "privatebrowsing",
    "private browsing",
    "private window",
    "incognito",
    "inprivate",
    "инкогнито",
    "приватный просмотр",
    "приватное окно",
)

# Источник медиа → процессы, у которых смотрим заголовки окон.
_BROWSER_PROCESSES = (
    ("firefox", ("firefox.exe",)),
    ("308046b0af4a39cb", ("firefox.exe",)),
    ("chrome", ("chrome.exe",)),
    ("msedge", ("msedge.exe",)),
    ("brave", ("brave.exe",)),
    ("opera", ("opera.exe",)),
    ("vivaldi", ("vivaldi.exe",)),
    ("yandex", ("browser.exe", "yandex.exe")),
)


def _browser_process_names(application_id: str) -> tuple[str, ...]:
    lowered = (application_id or "").lower()
    for hint, process_names in _BROWSER_PROCESSES:
        if hint in lowered:
            return process_names
    return ()


def _visible_window_titles(process_names: tuple[str, ...]) -> list[str]:
    """Заголовки видимых окон указанных процессов (без падений)."""
    if (
        not process_names
        or win32gui is None
        or win32process is None
        or psutil is None
    ):
        return []

    titles: list[str] = []
    names = set(process_names)
    process_cache: dict[int, str] = {}

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            length = win32gui.GetWindowTextLength(hwnd)
            if length <= 0:
                return True
            title = win32gui.GetWindowText(hwnd)
        except Exception:
            return True
        if not title:
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            process_name = process_cache.get(pid)
            if process_name is None:
                process_name = psutil.Process(pid).name().lower()
                process_cache[pid] = process_name
        except Exception:
            return True
        if process_name in names:
            titles.append(title)
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        LOGGER.debug("Не удалось прочитать заголовки окон браузера", exc_info=True)
    return titles


def _normalized_title(value: str) -> str:
    return " ".join((value or "").lower().split())


def _title_matches_private(probe: str, private_title: str) -> bool:
    """Сравнивает название трека с заголовком приватного окна.

    Заголовок окна часто обрезан, поэтому кроме полного вхождения проверяем
    первые два значимых слова: «Rick Astley - Never Gonna…» и «Rick Astley —
    Приватный просмотр» должны считаться одним и тем же медиа.
    """
    if not probe:
        return False
    if probe in private_title:
        return True
    words = [word for word in probe.split() if len(word) >= 2]
    if len(words) >= 2:
        prefix = " ".join(words[:2])
        if len(prefix) >= 6 and prefix in private_title:
            return True
    return False


def is_private_browsing(
    application_id: str,
    media_title: str = "",
    media_artist: str = "",
) -> bool:
    """True, если медиаисточник — браузер в режиме инкогнито.

    Сначала проверяем сам AUMID (Firefox отдаёт отдельный
    ``...;PrivateBrowsingAUMID``), затем — заголовки окон браузера, потому что
    Chromium-браузеры используют один и тот же AUMID для обычных и приватных
    окон.

    Если приватное окно открыто параллельно с обычным, подавляем трек только
    когда его название совпадает с заголовком приватного окна (YouTube и
    другие сайты пишут название ролика в заголовок) или когда других окон
    браузера нет. Так приватный просмотр не утекает, но фоновая музыка в
    обычном окне не пропадает из-за случайно открытой приватной вкладки.
    """
    normalized = (application_id or "").strip()
    if not normalized:
        return False
    lowered = normalized.lower()
    if any(hint in lowered for hint in _PRIVATE_BROWSING_HINTS):
        return True

    process_names = _browser_process_names(lowered)
    if not process_names:
        return False

    private_titles: list[str] = []
    public_titles: list[str] = []
    for title in _visible_window_titles(process_names):
        title_lowered = title.lower()
        if any(hint in title_lowered for hint in _PRIVATE_BROWSING_HINTS):
            private_titles.append(_normalized_title(title))
        else:
            public_titles.append(title_lowered)
    if not private_titles:
        return False

    title_probe = _normalized_title(media_title)
    artist_probe = _normalized_title(media_artist)
    if not title_probe and not artist_probe:
        # Названия нет — не рискуем показывать содержимое браузера.
        return True
    if not public_titles:
        # Все окна браузера приватные: медиа точно из них.
        return True
    for probe in (title_probe, artist_probe):
        if len(probe) < 5:
            continue
        if any(
            _title_matches_private(probe, private_title)
            for private_title in private_titles
        ):
            return True
    return False


def friendly_media_source(application_id: str) -> str:
    """Преобразует AUMID приложения в короткое читаемое имя."""
    normalized = (application_id or "").strip()
    if not normalized:
        return ""
    lowered = normalized.lower()
    for hint, display_name in _MEDIA_SOURCE_NAMES:
        if hint in lowered:
            return display_name
    tail = normalized.rsplit("!", 1)[0].rsplit("\\", 1)[-1]
    tail = tail.rsplit("_", 1)[0]
    if tail.lower().endswith(".exe"):
        tail = tail[:-4]
    return tail[:28] or application_id[:28]


def _format_bytes_for_log(value: int) -> str:
    return f"{value / (1024 ** 3):.1f} GiB"


def _com_initialize_mta() -> bool:
    """Инициализирует COM в режиме MTA. Возвращает True при успехе."""
    if comtypes is None:
        return False
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        return True
    except OSError:
        return False
    except Exception:  # pragma: no cover - неожиданные ошибки COM
        LOGGER.debug("Не удалось инициализировать COM (MTA)", exc_info=True)
        return False


def _com_uninitialize(initialized: bool) -> None:
    if not initialized or comtypes is None:
        return
    try:
        comtypes.CoUninitialize()
    except Exception:  # pragma: no cover
        LOGGER.debug("Ошибка CoUninitialize", exc_info=True)


# ---------------------------------------------------------------------------
# Медиасеанс Windows
# ---------------------------------------------------------------------------

class MediaSessionMonitor(QThread):
    """Опрашивает Windows.Media.Control и управляет воспроизведением."""

    snapshot_changed = pyqtSignal(object)

    POLL_INTERVAL_SECONDS = 0.55
    COMMAND_POLL_SLICE_SECONDS = 0.05
    MANAGER_RETRY_SECONDS = 5.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._commands: "queue.Queue[object]" = queue.Queue()
        self._cached_source_identity = ""
        self._cached_artwork_key = ""
        self._last_snapshot: Optional[MediaSnapshot] = None
        self._last_manager_attempt = 0.0

    def submit_command(self, command: str) -> None:
        """Вызывается из GUI-потока: play_pause, next, previous."""
        if command in {"play_pause", "next", "previous"}:
            self._commands.put(command)

    def submit_seek(self, position_seconds: float) -> None:
        """Перематывает текущий трек на указанную позицию."""
        try:
            position = max(0.0, float(position_seconds))
        except (TypeError, ValueError):
            return
        self._commands.put(("seek", position))

    def stop(self) -> None:
        self.requestInterruption()

    # ----- поток ---------------------------------------------------------
    def run(self) -> None:
        com_initialized = _com_initialize_mta()
        event_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(event_loop)
        try:
            event_loop.run_until_complete(self._monitor_forever())
        except Exception:
            LOGGER.exception("Монитор медиасеансов остановлен из-за ошибки")
        finally:
            try:
                pending = asyncio.all_tasks(event_loop)
                for task in pending:
                    task.cancel()
                if pending:
                    event_loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            except Exception:
                LOGGER.debug("Не удалось завершить задачи asyncio", exc_info=True)
            event_loop.close()
            asyncio.set_event_loop(None)
            _com_uninitialize(com_initialized)

    async def _monitor_forever(self) -> None:
        manager = None
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager,
            )
        except ImportError:
            LOGGER.warning("winrt-Windows.Media.Control не установлен")
            self._emit_snapshot(MediaSnapshot(is_available=False))
            return

        while not self.isInterruptionRequested():
            if manager is None:
                now = time.monotonic()
                if now - self._last_manager_attempt >= self.MANAGER_RETRY_SECONDS:
                    self._last_manager_attempt = now
                    try:
                        manager = (
                            await GlobalSystemMediaTransportControlsSessionManager.request_async()
                        )
                    except Exception:
                        LOGGER.debug("Не удалось получить медиаменеджер", exc_info=True)
                        manager = None

            if manager is not None:
                try:
                    await self._process_pending_commands(manager)
                    snapshot = await self._read_snapshot(manager)
                    self._emit_snapshot(snapshot)
                except Exception:
                    LOGGER.debug("Ошибка чтения медиасеанса", exc_info=True)
                    manager = None
                    self._emit_snapshot(MediaSnapshot(is_available=False))

            await self._interruptible_delay(self.POLL_INTERVAL_SECONDS)

    async def _interruptible_delay(self, total_seconds: float) -> None:
        """Спит короткими порциями, успевая обрабатывать команды."""
        deadline = time.monotonic() + total_seconds
        while not self.isInterruptionRequested() and time.monotonic() < deadline:
            await asyncio.sleep(self.COMMAND_POLL_SLICE_SECONDS)
            if not self._commands.empty():
                return

    async def _process_pending_commands(self, manager) -> None:
        session = self._select_session(manager)
        if session is None:
            self._commands = queue.Queue()
            return
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                if isinstance(command, tuple) and command and command[0] == "seek":
                    position = max(0.0, float(command[1]))
                    await session.try_change_playback_position_async(
                        timedelta(seconds=position)
                    )
                elif command == "play_pause":
                    await session.try_toggle_play_pause_async()
                elif command == "next":
                    await session.try_skip_next_async()
                elif command == "previous":
                    await session.try_skip_previous_async()
            except Exception:
                LOGGER.debug("Не удалось выполнить медиакоманду %s", command, exc_info=True)

    def _select_session(self, manager):
        try:
            current = manager.get_current_session()
        except Exception:
            current = None

        if current is not None and self._session_is_playing(current):
            return current

        fallback = current
        try:
            sessions = list(manager.get_sessions())
        except Exception:
            sessions = []

        for session in sessions:
            if self._session_is_playing(session):
                return session
            if fallback is None:
                fallback = session
        return fallback

    @staticmethod
    def _playback_status_name(session) -> str:
        """Возвращает статус воспроизведения в виде строки.

        winrt отдаёт enum GlobalSystemMediaTransportControlsSessionPlaybackStatus,
        у которого str() равен числу («5»), а не имени. Поэтому берём .name,
        а для строковых значений (тесты, другие версии winrt) — сам текст.
        """
        try:
            status = session.get_playback_info().playback_status
        except Exception:
            return "stopped"
        name = getattr(status, "name", None)
        if name:
            return str(name).lower()
        return str(status).lower().rsplit(".", 1)[-1]

    @classmethod
    def _session_is_playing(cls, session) -> bool:
        return cls._playback_status_name(session) == "playing"

    async def _read_snapshot(self, manager) -> MediaSnapshot:
        session = self._select_session(manager)
        if session is None:
            return MediaSnapshot(is_available=False)

        try:
            media_properties = await session.try_get_media_properties_async()
        except Exception:
            return MediaSnapshot(is_available=False)

        if media_properties is None:
            return MediaSnapshot(is_available=False)

        title = (media_properties.title or "").strip()
        artist = (media_properties.artist or "").strip()
        album = (media_properties.album_title or "").strip()
        try:
            source_application = session.source_app_user_model_id or ""
        except Exception:
            source_application = ""

        if is_private_browsing(source_application, title, artist):
            # Не отдаём дальше ни название, ни исполнителя, ни позицию:
            # приватный просмотр не должен попадать в остров и Discord.
            LOGGER.debug("Приватный режим браузера: медиа не отслеживается")
            return MediaSnapshot(
                is_available=False,
                source_application=friendly_media_source(source_application),
                is_private=True,
            )

        status_raw = self._playback_status_name(session)
        if status_raw.endswith("playing"):
            playback_status = "playing"
        elif status_raw.endswith("paused"):
            playback_status = "paused"
        else:
            playback_status = "stopped"

        position_seconds = 0.0
        duration_seconds = 0.0
        try:
            timeline = session.get_timeline_properties()
            if timeline is not None:
                position_seconds = max(0.0, timeline.position.total_seconds())
                duration_seconds = max(0.0, timeline.end_time.total_seconds())
                if duration_seconds > 0.0:
                    position_seconds = min(position_seconds, duration_seconds)
        except Exception:
            LOGGER.debug("Не удалось прочитать таймлайн трека", exc_info=True)

        if not title and not artist and playback_status == "stopped":
            return MediaSnapshot(is_available=False)

        source_identity = "\x1f".join(
            (title, artist, album, source_application)
        )
        artwork_key = self._cached_artwork_key
        artwork_bytes: Optional[bytes] = None

        if source_identity != self._cached_source_identity:
            self._cached_source_identity = source_identity
            artwork_bytes = await self._read_thumbnail_bytes(media_properties)
            digest = hashlib.sha1(source_identity.encode("utf-8", "ignore")).hexdigest()
            artwork_key = digest if artwork_bytes else f"{digest}:no-art"
            self._cached_artwork_key = artwork_key
        else:
            artwork_key = self._cached_artwork_key

        return MediaSnapshot(
            is_available=True,
            title=title,
            artist=artist,
            album=album,
            source_application=friendly_media_source(source_application),
            playback_status=playback_status,
            artwork_key=artwork_key,
            artwork_bytes=artwork_bytes,
            position_seconds=position_seconds,
            duration_seconds=duration_seconds,
        )

    async def _read_thumbnail_bytes(self, media_properties) -> Optional[bytes]:
        try:
            thumbnail_reference = media_properties.thumbnail
            if thumbnail_reference is None:
                return None
            stream = await thumbnail_reference.open_read_async()
            if stream is None:
                return None
            stream_size = int(stream.size)
            if stream_size <= 0 or stream_size > 16 * 1024 * 1024:
                return None
            from winrt.windows.storage.streams import DataReader

            reader = DataReader(stream)
            try:
                loaded = await reader.load_async(stream_size)
                if int(loaded) <= 0:
                    return None
                buffer = bytearray(int(loaded))
                reader.read_bytes(buffer)
                return bytes(buffer)
            finally:
                try:
                    reader.close()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
        except Exception:
            LOGGER.debug("Не удалось прочитать обложку трека", exc_info=True)
            return None

    def _emit_snapshot(self, snapshot: MediaSnapshot) -> None:
        if snapshot == self._last_snapshot:
            return
        self._last_snapshot = snapshot
        # Байты обложки отправляются только при смене трека, чтобы не копировать
        # крупные буферы каждый цикл опроса.
        self.snapshot_changed.emit(snapshot)


# ---------------------------------------------------------------------------
# Системная громкость
# ---------------------------------------------------------------------------

if AudioEndpointVolumeCallback is not None:
    class _EndpointVolumeBridge(AudioEndpointVolumeCallback):
        """Проксирует COM-уведомления громкости в обычную очередь."""

        def __init__(self, notifications: "queue.Queue[tuple[float, bool]]") -> None:
            super().__init__()
            self._notifications = notifications

        def on_notify(
            self,
            new_volume: float,
            new_mute: bool,
            event_context,
            channels: int,
            channel_volumes,
        ) -> None:
            self._notifications.put((float(new_volume), bool(new_mute)))
else:  # pragma: no cover
    _EndpointVolumeBridge = None  # type: ignore[assignment]


class VolumeMonitor(QThread):
    """Следит за системной громкостью через pycaw и COM-callback."""

    snapshot_changed = pyqtSignal(object)

    POLL_INTERVAL_SECONDS = 0.20
    PUMP_INTERVAL_SECONDS = 0.03

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._notifications: "queue.Queue[tuple[float, bool]]" = queue.Queue()
        self._commands: "queue.Queue[tuple[str, int]]" = queue.Queue()
        self._last_level: Optional[int] = None
        self._last_muted: Optional[bool] = None
        self._last_emitted: Optional[VolumeSnapshot] = None
        self._has_emitted_initial = False

    def set_volume_percent(self, percent: int) -> None:
        """Ставит громкость из GUI-потока; команда выполнится в COM-потоке."""
        try:
            level = max(0, min(100, int(round(float(percent)))))
        except (TypeError, ValueError):
            return
        self._commands.put(("set", level))

    def toggle_mute(self) -> None:
        self._commands.put(("toggle", 0))

    def stop(self) -> None:
        self.requestInterruption()

    def run(self) -> None:
        if pythoncom is None or AudioUtilities is None or _EndpointVolumeBridge is None:
            LOGGER.warning("pycaw/COM недоступны: мониторинг громкости отключён")
            self.snapshot_changed.emit(VolumeSnapshot(is_available=False))
            return

        com_initialized = False
        try:
            pythoncom.CoInitialize()
            com_initialized = True
        except Exception:
            LOGGER.debug("Не удалось выполнить CoInitialize в потоке громкости", exc_info=True)

        volume_interface = None
        callback = None
        try:
            device = AudioUtilities.GetSpeakers()
            if device is None:
                raise RuntimeError("Аудиоустройство не найдено")
            volume_interface = device.EndpointVolume
            callback = _EndpointVolumeBridge(self._notifications)
            try:
                volume_interface.RegisterControlChangeNotify(callback)
            except Exception:
                LOGGER.debug("Callback громкости недоступен, используется опрос", exc_info=True)
                callback = None

            self._read_and_emit(volume_interface, force_initial=True)
            last_poll = time.monotonic()

            while not self.isInterruptionRequested():
                processed_notification = False
                while True:
                    try:
                        level, muted = self._notifications.get_nowait()
                    except queue.Empty:
                        break
                    processed_notification = True
                    self._update_from_values(level, muted)

                if com_initialized:
                    try:
                        pythoncom.PumpWaitingMessages()
                    except Exception:
                        LOGGER.debug("PumpWaitingMessages завершился ошибкой", exc_info=True)

                if self._apply_pending_commands(volume_interface):
                    self._read_and_emit(volume_interface)

                now = time.monotonic()
                if now - last_poll >= self.POLL_INTERVAL_SECONDS:
                    last_poll = now
                    self._read_and_emit(volume_interface)

                if not processed_notification:
                    time.sleep(self.PUMP_INTERVAL_SECONDS)
        except Exception:
            LOGGER.exception("Мониторинг громкости остановлен из-за ошибки")
        finally:
            if volume_interface is not None and callback is not None:
                try:
                    volume_interface.UnregisterControlChangeNotify(callback)
                except Exception:
                    LOGGER.debug("Не удалось снять callback громкости", exc_info=True)
            callback = None
            volume_interface = None
            if com_initialized:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    LOGGER.debug("Ошибка CoUninitialize в потоке громкости", exc_info=True)

    def _apply_pending_commands(self, volume_interface) -> bool:
        """Выполняет set/toggle в том же потоке, где живёт COM-интерфейс."""
        changed = False
        while True:
            try:
                command, value = self._commands.get_nowait()
            except queue.Empty:
                return changed
            try:
                if command == "set":
                    volume_interface.SetMasterVolumeLevelScalar(
                        max(0.0, min(1.0, value / 100.0)), None
                    )
                    if volume_interface.GetMute():
                        volume_interface.SetMute(False, None)
                elif command == "toggle":
                    volume_interface.SetMute(
                        not bool(volume_interface.GetMute()), None
                    )
                changed = True
            except Exception:
                LOGGER.debug("Не удалось применить команду громкости", exc_info=True)

    def _read_and_emit(self, volume_interface, force_initial: bool = False) -> None:
        try:
            level_scalar = float(volume_interface.GetMasterVolumeLevelScalar())
            muted = bool(volume_interface.GetMute())
        except Exception:
            LOGGER.debug("Не удалось прочитать уровень громкости", exc_info=True)
            return
        self._update_from_values(level_scalar, muted, force_initial)

    def _update_from_values(
        self,
        level_scalar: float,
        muted: bool,
        force_initial: bool = False,
    ) -> None:
        percent = max(0, min(100, int(round(level_scalar * 100))))

        if (
            not force_initial
            and self._last_level == percent
            and self._last_muted == muted
        ):
            return

        direction = "unchanged"
        if self._last_level is not None and percent != self._last_level:
            direction = "up" if percent > self._last_level else "down"

        snapshot = VolumeSnapshot(
            level_percent=percent,
            muted=muted,
            direction=direction,
            is_initial=not self._has_emitted_initial or force_initial,
        )
        self._last_level = percent
        self._last_muted = muted
        self._has_emitted_initial = True
        if snapshot != self._last_emitted:
            self._last_emitted = snapshot
            self.snapshot_changed.emit(snapshot)


# ---------------------------------------------------------------------------
# Загрузка процессора и памяти
# ---------------------------------------------------------------------------

class SystemStatsMonitor(QThread):
    """Периодически отправляет нагрузку CPU и RAM."""

    snapshot_changed = pyqtSignal(object)

    POLL_INTERVAL_SECONDS = 1.5

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self.requestInterruption()
        self._stop_event.set()

    def run(self) -> None:
        try:
            psutil.cpu_percent(interval=0.2)
            memory = psutil.virtual_memory()
            while not self.isInterruptionRequested():
                cpu_percent = float(psutil.cpu_percent(interval=None))
                memory = psutil.virtual_memory()
                snapshot = SystemStatsSnapshot(
                    cpu_percent=max(0.0, min(100.0, cpu_percent)),
                    memory_percent=float(memory.percent),
                    memory_used_gigabytes=memory.used / (1024 ** 3),
                    memory_total_gigabytes=memory.total / (1024 ** 3),
                    logical_cores=psutil.cpu_count(logical=True) or 0,
                )
                self.snapshot_changed.emit(snapshot)
                self._stop_event.wait(self.POLL_INTERVAL_SECONDS)
        except Exception:
            LOGGER.exception("Мониторинг нагрузки системы остановлен")
        finally:
            self._stop_event.clear()


# ---------------------------------------------------------------------------
# USB-накопители
# ---------------------------------------------------------------------------

class UsbDriveMonitor(QThread):
    """Отслеживает появление и извлечение съёмных дисков."""

    drive_event = pyqtSignal(object)

    POLL_INTERVAL_SECONDS = 1.8
    REMOVABLE_DRIVE_TYPE = 2  # DRIVE_REMOVABLE

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop_event = threading.Event()
        self._known_drives: dict[str, UsbDriveEvent] = {}

    def stop(self) -> None:
        self.requestInterruption()
        self._stop_event.set()

    def run(self) -> None:
        try:
            self._known_drives = self._scan_removable_drives()
            while not self.isInterruptionRequested():
                self._stop_event.wait(self.POLL_INTERVAL_SECONDS)
                if self.isInterruptionRequested():
                    break
                try:
                    current_drives = self._scan_removable_drives()
                except Exception:
                    LOGGER.debug("Не удалось просканировать диски", exc_info=True)
                    continue

                for drive_letter, drive_state in current_drives.items():
                    if drive_letter not in self._known_drives:
                        self.drive_event.emit(drive_state)
                        LOGGER.info(
                            "Подключён накопитель %s (%s)",
                            drive_letter,
                            _format_bytes_for_log(drive_state.total_bytes),
                        )

                for drive_letter, drive_state in self._known_drives.items():
                    if drive_letter not in current_drives:
                        self.drive_event.emit(
                            UsbDriveEvent(
                                connected=False,
                                drive_letter=drive_state.drive_letter,
                                volume_label=drive_state.volume_label,
                            )
                        )
                        LOGGER.info("Извлечён накопитель %s", drive_letter)

                self._known_drives = current_drives
        except Exception:
            LOGGER.exception("Мониторинг USB-накопителей остановлен")
        finally:
            self._stop_event.clear()

    def _scan_removable_drives(self) -> dict[str, UsbDriveEvent]:
        drives: dict[str, UsbDriveEvent] = {}
        if win32file is None or win32api is None:
            return drives

        try:
            partitions = psutil.disk_partitions(all=False)
        except Exception:
            return drives

        for partition in partitions:
            mountpoint = partition.mountpoint
            if not mountpoint:
                continue
            drive_letter = mountpoint[:2].upper()
            if len(drive_letter) != 2 or drive_letter[1] != ":":
                continue
            if drive_letter[0] < "C":
                continue
            try:
                drive_type = win32file.GetDriveType(mountpoint)
            except Exception:
                continue
            if drive_type != self.REMOVABLE_DRIVE_TYPE:
                continue

            volume_label = ""
            try:
                volume_label = win32api.GetVolumeInformation(mountpoint)[0] or ""
            except Exception:
                volume_label = ""

            total_bytes = 0
            free_bytes = 0
            try:
                usage = psutil.disk_usage(mountpoint)
                total_bytes = int(usage.total)
                free_bytes = int(usage.free)
            except (OSError, PermissionError):
                pass

            drives[drive_letter] = UsbDriveEvent(
                connected=True,
                drive_letter=drive_letter,
                volume_label=volume_label,
                total_bytes=total_bytes,
                free_bytes=free_bytes,
            )
        return drives


# ---------------------------------------------------------------------------
# Полноэкранные приложения
# ---------------------------------------------------------------------------

class FullscreenMonitor(QThread):
    """Определяет игры, видеоплееры и браузеры в полноэкранном режиме."""

    fullscreen_changed = pyqtSignal(object)

    POLL_INTERVAL_SECONDS = 1.0
    EXCLUDED_WINDOW_CLASSES = {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
        "ApplicationManager_DesktopShellWindow",
        "MultitaskingViewFrame",
        "ForegroundStaging",
    }
    QUNS_RUNNING_D3D_FULL_SCREEN = 3
    QUNS_PRESENTATION_MODE = 4

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop_event = threading.Event()
        self._last_state = FullscreenState(is_fullscreen=False)

    def stop(self) -> None:
        self.requestInterruption()
        self._stop_event.set()

    def run(self) -> None:
        try:
            while not self.isInterruptionRequested():
                try:
                    state = self._detect_fullscreen_state()
                except Exception:
                    LOGGER.debug("Ошибка определения полноэкранного окна", exc_info=True)
                    state = FullscreenState(is_fullscreen=False)
                if (
                    state.is_fullscreen != self._last_state.is_fullscreen
                    or (
                        state.is_fullscreen
                        and state.window_title != self._last_state.window_title
                    )
                ):
                    self._last_state = state
                    self.fullscreen_changed.emit(state)
                self._stop_event.wait(self.POLL_INTERVAL_SECONDS)
        except Exception:
            LOGGER.exception("Мониторинг полноэкранных приложений остановлен")
        finally:
            self._stop_event.clear()

    def _detect_fullscreen_state(self) -> FullscreenState:
        if win32gui is None or win32api is None or win32con is None:
            return FullscreenState(is_fullscreen=False)

        notification_state = self._query_notification_state()
        foreground_window = win32gui.GetForegroundWindow()
        if not foreground_window or not win32gui.IsWindowVisible(foreground_window):
            return FullscreenState(is_fullscreen=False)

        try:
            window_process_id = win32process.GetWindowThreadProcessId(foreground_window)[1]
        except Exception:
            window_process_id = 0
        if window_process_id == os.getpid():
            return FullscreenState(is_fullscreen=False)

        class_name = ""
        window_title = ""
        try:
            class_name = win32gui.GetClassName(foreground_window)
            window_title = win32gui.GetWindowText(foreground_window)
        except Exception:
            pass
        if class_name in self.EXCLUDED_WINDOW_CLASSES:
            return FullscreenState(is_fullscreen=False)

        try:
            placement = win32gui.GetWindowPlacement(foreground_window)
            if placement[1] == win32con.SW_SHOWMAXIMIZED:
                return FullscreenState(is_fullscreen=False)
        except Exception:
            pass

        try:
            window_rect = win32gui.GetWindowRect(foreground_window)
            monitor_handle = win32api.MonitorFromWindow(
                foreground_window, win32con.MONITOR_DEFAULTTONEAREST
            )
            monitor_info = win32api.GetMonitorInfo(monitor_handle)
            monitor_rect = monitor_info["Monitor"]
        except Exception:
            return FullscreenState(is_fullscreen=False)

        tolerance = 3
        covers_monitor = (
            window_rect[0] <= monitor_rect[0] + tolerance
            and window_rect[1] <= monitor_rect[1] + tolerance
            and window_rect[2] >= monitor_rect[2] - tolerance
            and window_rect[3] >= monitor_rect[3] - tolerance
        )
        if not covers_monitor:
            return FullscreenState(is_fullscreen=False)

        try:
            style = win32gui.GetWindowLong(foreground_window, win32con.GWL_STYLE)
            has_caption = bool(style & win32con.WS_CAPTION)
        except Exception:
            has_caption = True

        notification_fullscreen = notification_state in {
            self.QUNS_RUNNING_D3D_FULL_SCREEN,
            self.QUNS_PRESENTATION_MODE,
        }
        if not notification_fullscreen and has_caption:
            return FullscreenState(is_fullscreen=False)

        process_name = ""
        if window_process_id:
            try:
                process_name = psutil.Process(window_process_id).name()
            except Exception:
                process_name = ""

        return FullscreenState(
            is_fullscreen=True,
            window_title=window_title,
            process_name=process_name,
        )

    @staticmethod
    def _query_notification_state() -> int:
        try:
            state = ctypes.c_int(0)
            result = ctypes.windll.shell32.SHQueryUserNotificationState(
                ctypes.byref(state)
            )
            if result == 0:
                return int(state.value)
        except Exception:
            pass
        return 0


# ---------------------------------------------------------------------------
# Общий координатор фоновых потоков
# ---------------------------------------------------------------------------

class MonitorHub:
    """Создаёт и аккуратно останавливает все фоновые мониторы."""

    def __init__(self, parent=None) -> None:
        self.media_monitor = MediaSessionMonitor(parent)
        self.volume_monitor = VolumeMonitor(parent)
        self.system_stats_monitor = SystemStatsMonitor(parent)
        self.usb_monitor = UsbDriveMonitor(parent)
        self.fullscreen_monitor = FullscreenMonitor(parent)
        self._all_monitors = (
            self.media_monitor,
            self.volume_monitor,
            self.system_stats_monitor,
            self.usb_monitor,
            self.fullscreen_monitor,
        )
        self._started = False

    def start_all(self) -> None:
        if self._started:
            return
        self._started = True
        for monitor in self._all_monitors:
            monitor.start()

    def stop_all(self) -> None:
        if not self._started:
            return
        self._started = False
        for monitor in self._all_monitors:
            monitor.requestInterruption()
            stop_method = getattr(monitor, "stop", None)
            if callable(stop_method):
                stop_method()
        for monitor in self._all_monitors:
            if not monitor.wait(2500):
                LOGGER.warning(
                    "Поток %s не завершился за 2.5 секунды",
                    type(monitor).__name__,
                )
                monitor.wait(2500)

