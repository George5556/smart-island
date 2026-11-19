"""Discord Rich Presence для Smart Island.

Присутствие работает через локальный IPC Discord (без сети и токенов):
остров показывает «DOROGOY ISLAND», текущий трек, приложение-источник
и таймер воспроизведения.

pypresence использует asyncio и на Windows ненадёжно переподключается из
фонового потока, поэтому обмен идёт в GUI-потоке по таймеру: подключение
занимает доли секунды, а сами обновления крошечные и отправляются редко.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from app_state import load_state, update_state
from system_monitors import MediaSnapshot

LOGGER = logging.getLogger(__name__)

DEFAULT_CLIENT_ID = "1572660678789959893"
CLIENT_ID_ENVIRONMENT_VARIABLE = "SMART_ISLAND_DISCORD_CLIENT_ID"
LARGE_IMAGE_KEY = "island_logo"
LARGE_IMAGE_TEXT = "DOROGOY ISLAND"
IDLE_DETAILS = "Ожидание медиа"
IDLE_STATE = "DOROGOY ISLAND"
MAX_FIELD_LENGTH = 128
STATE_KEY = "discord_presence_enabled"

TICK_INTERVAL_MS = 500
RECONNECT_INTERVAL_SECONDS = 15.0
UPDATE_THROTTLE_SECONDS = 4.2  # Discord: не чаще 5 обновлений за 20 секунд.
HEARTBEAT_SECONDS = 45.0
SEEK_JUMP_SECONDS = 2.0

try:
    from pypresence import ActivityType, Presence
    from pypresence.exceptions import PyPresenceException
except ImportError:  # pragma: no cover - приложение продолжит работать без RPC
    ActivityType = None
    Presence = None

    class PyPresenceException(Exception):
        """Заглушка, когда pypresence не установлен."""


def _discord_client_id() -> str:
    return os.environ.get(
        CLIENT_ID_ENVIRONMENT_VARIABLE, DEFAULT_CLIENT_ID
    ).strip()


def _truncate(value: str) -> str:
    text = " ".join(str(value).split())
    if len(text) <= MAX_FIELD_LENGTH:
        return text
    return text[: MAX_FIELD_LENGTH - 1].rstrip() + "…"


@dataclass(frozen=True)
class PresencePayload:
    """Готовое состояние активности для Discord."""

    details: str
    state: str
    start: Optional[int] = None
    end: Optional[int] = None

    def signature(self) -> tuple[str, str, bool]:
        return (self.details, self.state, self.start is not None)


class DiscordPresenceController(QObject):
    """Держит соединение с Discord и обновляет карточку активности."""

    status_changed = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._snapshot = MediaSnapshot()
        self._enabled = bool(load_state().get(STATE_KEY, True))
        self._client = None
        self._status = ""
        self._last_connect_attempt = 0.0
        self._last_sent_at = 0.0
        self._last_sent_signature: Optional[tuple[str, str, bool]] = None
        self._use_large_image = True
        self._anchor_position = 0.0
        self._anchor_time = time.monotonic()
        self._last_reported_position = -1.0
        self._last_identity = ""
        self._was_playing = False
        self._started = False
        self._private_mode = False

        self._timer = QTimer(self)
        self._timer.setInterval(TICK_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    # ----- управление из приложения --------------------------------------
    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def status(self) -> str:
        return self._status

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._timer.start()
        self._set_status("connecting" if self._enabled else "disabled")

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self._private_mode = False
        update_state(**{STATE_KEY: enabled})
        if enabled:
            self._last_connect_attempt = 0.0
            self._set_status("connecting")
            self._tick()
        else:
            self._disconnect(clear=True)
            self._set_status("disabled")

    def submit_snapshot(self, snapshot: MediaSnapshot) -> None:
        self._snapshot = snapshot

    def stop(self) -> None:
        self._started = False
        self._private_mode = False
        self._timer.stop()
        self._disconnect(clear=True)

    # ----- периодическое обновление --------------------------------------
    def _tick(self) -> None:
        if not self._started:
            return
        if not self._enabled:
            return

        if self._snapshot.is_private:
            # В приватном режиме не только скрываем трек, но и полностью
            # убираем карточку активности из Discord.
            if not self._private_mode:
                self._private_mode = True
                self._set_status("private")
                if self._client is not None:
                    try:
                        self._client.clear()
                    except Exception:
                        LOGGER.debug(
                            "Не удалось очистить активность в приватном режиме",
                            exc_info=True,
                        )
                    self._last_sent_signature = None
                    self._last_sent_at = time.monotonic()
            return
        if self._private_mode:
            self._private_mode = False
            self._last_sent_signature = None
            self._set_status(
                "connected" if self._client is not None else "connecting"
            )

        if Presence is None:
            self._set_status("unavailable")
            return
        if self._client is None:
            if not self._try_connect():
                return
        self._send_if_needed()

    # ----- соединение -----------------------------------------------------
    def _try_connect(self) -> bool:
        now = time.monotonic()
        if now - self._last_connect_attempt < RECONNECT_INTERVAL_SECONDS:
            return False
        self._last_connect_attempt = now

        client_id = _discord_client_id()
        if not client_id:
            self._set_status("unavailable")
            return False

        client = None
        try:
            client = Presence(
                client_id,
                pipe=None,
                connection_timeout=2,
                response_timeout=2,
            )
            client.connect()
            self._client = client
            self._last_sent_signature = None
            self._last_sent_at = 0.0
            self._set_status("connected")
            LOGGER.info("Discord Rich Presence подключён")
            return True
        except (PyPresenceException, OSError, ValueError) as error:
            self._set_status("disconnected")
            LOGGER.debug("Discord RPC недоступен: %s", error)
            if client is not None:
                self._close_client(client)
            return False

    def _disconnect(self, clear: bool) -> None:
        client = self._client
        self._client = None
        self._last_sent_signature = None
        if client is None:
            return
        if clear:
            try:
                client.clear()
            except Exception:
                LOGGER.debug("Не удалось очистить активность Discord", exc_info=True)
        self._close_client(client)
        if self._status == "connected":
            self._set_status("disconnected")

    @staticmethod
    def _close_client(client) -> None:
        try:
            client.close()
        except Exception:
            LOGGER.debug("Не удалось закрыть соединение с Discord", exc_info=True)

    def _set_status(self, status: str) -> None:
        if status != self._status:
            self._status = status
            self.status_changed.emit(status)

    # ----- формирование и отправка ---------------------------------------
    def _effective_position(self, snapshot: MediaSnapshot, now: float) -> float:
        """Позиция с локальным досчётом для плееров со «замороженным» временем."""
        identity = "\x1f".join(
            (snapshot.title, snapshot.artist, snapshot.album)
        )
        reported = max(0.0, snapshot.position_seconds)
        if identity != self._last_identity:
            self._last_identity = identity
            self._anchor_position = reported
            self._anchor_time = now
        elif abs(reported - self._last_reported_position) > 0.05:
            self._anchor_position = reported
            self._anchor_time = now
        self._last_reported_position = reported

        if snapshot.is_playing and not self._was_playing:
            # Продолжение после паузы: таймер стартует с текущего места.
            self._anchor_time = now
        elif not snapshot.is_playing and self._was_playing:
            # Пауза: фиксируем досчитанную позицию, чтобы она не «прыгала».
            self._anchor_position += max(0.0, now - self._anchor_time)
            self._anchor_time = now

        if snapshot.is_playing:
            position = self._anchor_position + max(0.0, now - self._anchor_time)
        else:
            position = self._anchor_position
        self._was_playing = snapshot.is_playing

        duration = max(0.0, snapshot.duration_seconds)
        if duration > 0.0:
            position = min(position, duration)
        return max(0.0, position)

    def _build_payload(
        self, snapshot: MediaSnapshot, now: float
    ) -> PresencePayload:
        if not snapshot.is_available or not (snapshot.title or snapshot.artist):
            self._last_identity = ""
            self._last_reported_position = -1.0
            self._anchor_position = 0.0
            self._anchor_time = now
            self._was_playing = False
            return PresencePayload(IDLE_DETAILS, IDLE_STATE)

        title = _truncate(snapshot.title)
        artist = _truncate(snapshot.artist)
        if title and artist:
            details = _truncate(f"{title} — {artist}")
        else:
            details = title or artist
        state = _truncate(snapshot.source_application or LARGE_IMAGE_TEXT)

        position = self._effective_position(snapshot, now)
        start: Optional[int] = None
        end: Optional[int] = None
        if snapshot.is_playing:
            start = int(time.time() - position)
            duration = max(0.0, snapshot.duration_seconds)
            if duration > 0.0:
                end = int(time.time() + max(0.0, duration - position))
        return PresencePayload(details, state, start, end)

    def _seek_jumped(self, snapshot: MediaSnapshot) -> bool:
        if self._last_reported_position < 0.0:
            return False
        return (
            abs(snapshot.position_seconds - self._last_reported_position)
            > SEEK_JUMP_SECONDS
        )

    def _send_if_needed(self) -> None:
        snapshot = self._snapshot
        now_monotonic = time.monotonic()
        seek_jumped = self._seek_jumped(snapshot)
        payload = self._build_payload(snapshot, now_monotonic)
        signature = payload.signature()

        if (
            signature == self._last_sent_signature
            and not seek_jumped
            and now_monotonic - self._last_sent_at < HEARTBEAT_SECONDS
        ):
            return
        if now_monotonic - self._last_sent_at < UPDATE_THROTTLE_SECONDS:
            return

        if self._send_payload(payload):
            self._last_sent_signature = signature
            self._last_sent_at = now_monotonic

    def _send_payload(self, payload: PresencePayload) -> bool:
        client = self._client
        if client is None:
            return False

        arguments = {
            "details": payload.details,
            "state": payload.state,
            "start": payload.start,
            "end": payload.end,
            "large_image": LARGE_IMAGE_KEY if self._use_large_image else None,
            "large_text": LARGE_IMAGE_TEXT,
            "instance": False,
        }
        if ActivityType is not None:
            arguments["activity_type"] = ActivityType.LISTENING
        try:
            client.update(**arguments)
            return True
        except PyPresenceException as error:
            message = str(error).lower()
            LOGGER.debug("Не удалось обновить активность Discord: %s", error)
            if self._use_large_image and (
                "asset" in message or "image" in message or "payload" in message
            ):
                # Ассет мог ещё не закешироваться — показываем текст без картинки.
                self._use_large_image = False
                arguments["large_image"] = None
                arguments["large_text"] = None
                try:
                    client.update(**arguments)
                    return True
                except PyPresenceException:
                    pass
            self._handle_connection_loss()
            return False
        except (OSError, ValueError) as error:
            LOGGER.debug("Соединение с Discord потеряно: %s", error)
            self._handle_connection_loss()
            return False

    def _handle_connection_loss(self) -> None:
        self._disconnect(clear=False)
        self._set_status("disconnected")
