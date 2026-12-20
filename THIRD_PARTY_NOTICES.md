# Сторонние библиотеки

DOROGOY ISLAND использует следующие сторонние компоненты. Полные тексты
лицензий распространяются вместе с соответствующими пакетами.

| Компонент | Назначение | Лицензия |
| --- | --- | --- |
| [PyQt6](https://riverbankcomputing.com/software/pyqt/) | Графический интерфейс | GPL-3.0-only или коммерческая лицензия Riverbank |
| [pypresence](https://github.com/qwertyquerty/pypresence) | Discord Rich Presence через локальный IPC | MIT |
| [psutil](https://github.com/giampaolo/psutil) | Процессы, окна и системные показатели | BSD-3-Clause |
| [comtypes](https://github.com/enthought/comtypes) | COM-интерфейсы Windows | MIT |
| [pycaw](https://github.com/AndreMiras/pycaw) | Управление системной громкостью | MIT |
| [pywin32](https://github.com/mhammond/pywin32) | Win32 API | PSF-2.0 |
| [Windows Runtime / winrt](https://github.com/Media-Foundation/winrt) | Windows Media Control | MIT |
| [NumPy](https://numpy.org/) | Быстрый спектральный анализ звука (FFT) | BSD-3-Clause (и совместимые лицензии компонентов) |
| [SoundCard](https://github.com/bastibe/SoundCard) | Захват системного звука через WASAPI loopback | BSD-3-Clause |
| [cffi](https://cffi.readthedocs.io/) | Привязки к системным библиотекам для SoundCard | MIT-0 |
| [PyInstaller](https://pyinstaller.org/) | Сборка автономного exe | GPL-2.0-or-later с исключением для сборки приложений |

## PyQt6 и GPL

Проект распространяется под GNU GPL v3.0, потому что использует PyQt6 под
GPLv3. Если вы хотите использовать код проекта на условиях, несовместимых с
GPLv3, вам потребуется коммерческая лицензия PyQt6 от Riverbank Computing
или замена PyQt6 на PySide6.

## Discord

DOROGOY ISLAND использует локальный IPC Discord. Приложение не отправляет
данные на сторонние серверы, не требует токенов и не имеет телеметрии.
Название и логотип Discord принадлежат Discord Inc.
