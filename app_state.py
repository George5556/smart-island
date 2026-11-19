"""Небольшое JSON-хранилище состояния Smart Island.

Здесь лежат только пользовательские данные, которые должны переживать
перезапуск: например, файл в быстром буфере. Журнал и настройки приложения
хранятся отдельно.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Dict

LOGGER = logging.getLogger(__name__)


def application_data_directory() -> Path:
    """Возвращает каталог данных приложения в %LOCALAPPDATA%."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base_directory = Path(local_app_data)
    else:
        base_directory = Path(tempfile.gettempdir())
    return base_directory / "SmartIsland"


def state_file_path() -> Path:
    return application_data_directory() / "state.json"


def load_state() -> Dict[str, Any]:
    """Читает состояние; при ошибке возвращает пустой словарь."""
    path = state_file_path()
    try:
        with path.open("r", encoding="utf-8") as state_file:
            data = json.load(state_file)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: Dict[str, Any]) -> None:
    """Атомарно сохраняет состояние, чтобы не оставить битый JSON."""
    directory = application_data_directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = state_file_path()
        temporary_path = path.with_suffix(".json.tmp")
        with temporary_path.open("w", encoding="utf-8") as state_file:
            json.dump(state, state_file, ensure_ascii=False, indent=2)
        os.replace(temporary_path, path)
    except OSError:
        LOGGER.warning("Не удалось сохранить состояние приложения", exc_info=True)


def update_state(**values: Any) -> None:
    """Обновляет отдельные ключи, не затирая остальное состояние."""
    state = load_state()
    state.update(values)
    save_state(state)
