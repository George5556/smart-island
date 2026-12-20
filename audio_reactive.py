"""Реакция эквалайзера на звук: WASAPI loopback и анализ частот.

Захватывается только системный звук вывода (то, что слышно в наушниках или
колонках), без микрофона и без сети. По спектру считаются четыре полосы и
удар баса, чтобы полоски эквалайзера в свёрнутой капсуле шли под музыку.
"""

from __future__ import annotations

import logging
import threading
import time
import warnings
from typing import Optional, Tuple

from PyQt6.QtCore import QThread, pyqtSignal

LOGGER = logging.getLogger(__name__)

BAND_EDGES_HZ: Tuple[Tuple[float, float], ...] = (
    (45.0, 160.0),     # бас и бочка
    (160.0, 520.0),    # низкая середина
    (520.0, 1800.0),   # голос и инструменты
    (1800.0, 7500.0),  # высокие, тарелки, шипящие
)
BLOCK_FRAMES = 1024
EMIT_INTERVAL_SECONDS = 1.0 / 30.0
BEAT_RELEASE = 0.80
BEAT_MIN_INTERVAL_SECONDS = 0.11
SILENCE_RMS_THRESHOLD = 0.0010
PEAK_DECAY = 0.9985
PEAK_FLOORS = (0.60, 0.35, 0.22, 0.12)
ATTACK_COEFFICIENT = 0.72
RELEASE_COEFFICIENTS = (0.16, 0.20, 0.23, 0.27)
RANGE_DB = 22.0


class BandAnalyzer:
    """Превращает блоки аудио в 4 сглаженных уровня 0..1 с акцентом на бит."""

    def __init__(
        self, samplerate: int, block_frames: int = BLOCK_FRAMES
    ) -> None:
        import numpy as np

        self._np = np
        self._samplerate = int(samplerate)
        self._frames = int(block_frames)
        self._window = np.hanning(self._frames).astype(np.float64)
        frequencies = np.fft.rfftfreq(self._frames, 1.0 / self._samplerate)
        self._masks = [
            (frequencies >= low) & (frequencies < high)
            for low, high in BAND_EDGES_HZ
        ]
        self._peaks = np.array(PEAK_FLOORS, dtype=np.float64)
        self._envelopes = np.zeros(4, dtype=np.float64)
        self._bass_average = 0.0
        self._beat_envelope = 0.0
        self._last_beat_time = -10.0

    def process(self, data) -> Tuple[float, float, float, float]:
        np = self._np
        samples = np.asarray(data, dtype=np.float64)
        if samples.ndim == 2:
            samples = samples.mean(axis=1)
        if samples.size == 0:
            return self._current_levels()

        if samples.size < self._frames:
            padded = np.zeros(self._frames, dtype=np.float64)
            padded[: samples.size] = samples
            samples = padded
        elif samples.size > self._frames:
            samples = samples[: self._frames]

        rms = float(np.sqrt(np.mean(samples * samples)))
        spectrum = np.abs(np.fft.rfft(samples * self._window))
        amplitudes = np.zeros(4, dtype=np.float64)
        for index, mask in enumerate(self._masks):
            if mask.any():
                amplitudes[index] = float(
                    np.sqrt(np.mean(spectrum[mask] ** 2))
                )

        self._peaks = np.maximum(self._peaks * PEAK_DECAY, amplitudes)
        self._peaks = np.maximum(self._peaks, np.array(PEAK_FLOORS))

        db_ratio = 20.0 * np.log10(
            (amplitudes + 1e-6) / (self._peaks + 1e-6)
        )
        normalized = np.clip((db_ratio + RANGE_DB) / RANGE_DB, 0.0, 1.0)
        normalized = normalized * normalized * (3.0 - 2.0 * normalized)
        if rms < SILENCE_RMS_THRESHOLD:
            normalized[:] = 0.0

        for index in range(4):
            target = float(normalized[index])
            current = float(self._envelopes[index])
            if target > current:
                current += (target - current) * ATTACK_COEFFICIENT
            else:
                current += (target - current) * RELEASE_COEFFICIENTS[index]
            self._envelopes[index] = current

        now = time.monotonic()
        bass = float(amplitudes[0])
        beat = (
            rms >= SILENCE_RMS_THRESHOLD
            and bass > float(self._peaks[0]) * 0.22
            and bass > self._bass_average * 1.75
            and (now - self._last_beat_time) >= BEAT_MIN_INTERVAL_SECONDS
        )
        if beat:
            self._beat_envelope = 1.0
            self._last_beat_time = now
        else:
            self._beat_envelope *= BEAT_RELEASE
        self._bass_average = self._bass_average * 0.90 + bass * 0.10
        return self._current_levels()

    def _current_levels(self) -> Tuple[float, float, float, float]:
        levels = self._envelopes.copy()
        levels[0] = min(1.0, float(levels[0]) + 0.28 * self._beat_envelope)
        levels[1] = min(1.0, float(levels[1]) + 0.12 * self._beat_envelope)
        return (
            max(0.0, min(1.0, float(levels[0]))),
            max(0.0, min(1.0, float(levels[1]))),
            max(0.0, min(1.0, float(levels[2]))),
            max(0.0, min(1.0, float(levels[3]))),
        )


class AudioReactiveMonitor(QThread):
    """Фоновый поток: loopback звука -> 4 уровня для эквалайзера.

    Сигнал ``levels_changed`` передаёт кортеж из 4 чисел 0..1, либо ``None``,
    если захват недоступен (тогда остров возвращается к обычной синусоиде).
    """

    levels_changed = pyqtSignal(object)
    availability_changed = pyqtSignal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._stop_event = threading.Event()
        self._available = False

    @property
    def is_available(self) -> bool:
        return self._available

    def stop(self) -> None:
        self._stop_event.set()
        self.requestInterruption()
        self.wait(2500)

    def _set_available(self, available: bool) -> None:
        if self._available != available:
            self._available = available
            self.availability_changed.emit(available)

    def run(self) -> None:
        try:
            import soundcard as sc
        except Exception:
            LOGGER.exception("Не удалось загрузить soundcard")
            self._set_available(False)
            self.levels_changed.emit(None)
            return

        warning_class = getattr(sc, "SoundcardRuntimeWarning", None)
        if warning_class is not None:
            warnings.filterwarnings("ignore", category=warning_class)

        failure_logged = False
        while not self._stop_event.is_set():
            error: Optional[BaseException] = None
            try:
                self._capture_loop(sc)
                failure_logged = False
            except Exception as exc:  # noqa: BLE001 - поток не должен падать
                error = exc
            self._set_available(False)
            self.levels_changed.emit(None)
            if self._stop_event.is_set():
                break
            if error is not None:
                if not failure_logged:
                    LOGGER.warning(
                        "Реакция эквалайзера на звук недоступна: %s", error
                    )
                    LOGGER.debug("Подробности захвата звука", exc_info=True)
                    failure_logged = True
                if self._stop_event.wait(2.5):
                    break
            elif self._stop_event.wait(0.15):
                break

    def _capture_loop(self, sc) -> None:
        speaker = sc.default_speaker()
        if speaker is None:
            raise RuntimeError("устройство вывода звука не найдено")
        loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        if loopback is None or not getattr(loopback, "isloopback", False):
            raise RuntimeError("loopback-устройство не найдено")

        samplerate = 48000
        try:
            recorder = loopback.recorder(
                samplerate=samplerate, channels=2, blocksize=BLOCK_FRAMES
            )
        except Exception:
            samplerate = 44100
            recorder = loopback.recorder(
                samplerate=samplerate, channels=2, blocksize=BLOCK_FRAMES
            )

        analyzer = BandAnalyzer(samplerate)
        last_emit = 0.0
        last_levels: Optional[Tuple[float, float, float, float]] = None
        block_index = 0

        with recorder as active_recorder:
            self._set_available(True)
            LOGGER.info(
                "Реакция эквалайзера на звук активна: %s (%s Гц)",
                loopback.name,
                samplerate,
            )
            while not self._stop_event.is_set():
                raw_block = active_recorder.record(numframes=BLOCK_FRAMES)
                levels = analyzer.process(raw_block)
                now = time.monotonic()
                if now - last_emit >= EMIT_INTERVAL_SECONDS:
                    last_emit = now
                    rounded = tuple(round(level, 4) for level in levels)
                    changed = (
                        last_levels is None
                        or any(
                            abs(a - b) >= 0.01
                            for a, b in zip(rounded, last_levels)
                        )
                    )
                    if changed:
                        last_levels = rounded
                        self.levels_changed.emit(rounded)

                block_index += 1
                if block_index % 96 == 0:
                    try:
                        current = sc.default_speaker()
                        if current is None or current.id != speaker.id:
                            LOGGER.info(
                                "Устройство вывода изменилось — перезапуск захвата звука"
                            )
                            return
                    except Exception:
                        LOGGER.debug(
                            "Не удалось проверить устройство вывода", exc_info=True
                        )
