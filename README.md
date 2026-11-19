# DOROGOY ISLAND

[![Release](https://img.shields.io/github/v/release/George5556/smart-island?display_name=tag&sort=semver)](https://github.com/George5556/smart-island/releases/latest)
[![License: GPL v3](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4.svg)](https://github.com/George5556/smart-island/releases/latest)

Умный док-остров для Windows: медиа, громкость, CPU/RAM, USB-уведомления,
быстрый буфер для файлов и Discord Rich Presence в одной компактной капсуле
вверху экрана.

![Превью DOROGOY ISLAND](docs/preview-island.png)

## Скачать

Готовый установщик для друзей:

**[Скачать DOROGOY ISLAND с GitHub Releases](https://github.com/George5556/smart-island/releases/latest)**

Файл: `DOROGOY-ISLAND-Setup-1.0.0.exe`

Установка не требует администратора: приложение ставится в
`%LOCALAPPDATA%\Programs\DOROGOY ISLAND`.

> Установщик не подписан цифровым сертификатом. Windows SmartScreen может
> показать «Неизвестный издатель»: нажмите **Подробнее → Выполнить всё равно**.
> Это нормально для open-source проекта без платной подписи.

Для сборки из исходников или portable-запуска смотрите раздел
[«Сборка»](#сборка).

## Возможности

- Компактная капсула по центру верхней кромки экрана поверх всех окон.
- Плавное раскрытие с пружинной анимацией при наведении.
- Медиапанель: обложка, трек, исполнитель, кнопки «назад / пауза / вперёд».
- Акцентный цвет интерфейса подстраивается под обложку текущего трека.
- Полоса прогресса, время «сейчас / всего», перемотка кликом и перетаскиванием.
- Живые показатели CPU и RAM: кольцевые индикаторы и графики за последние минуты.
- Громкость колесом мыши, перетаскивание полосы и mute кликом по динамику.
- Уведомления о громкости и подключении/отключении USB-накопителей.
- Быстрый буфер: перетащите файл на остров; он сохраняется между запусками.
- Автоскрытие в полноэкранных приложениях и играх.
- Один экземпляр приложения и автоматический выбор активного медиасеанса Windows.

## Discord Rich Presence

В профиле Discord отображается:

```text
Слушает DOROGOY ISLAND
I Love — Dirty Dubsters, Steppa Style
Яндекс Музыка
[логотип]
0:42 — 4:36
```

- Название трека и исполнитель — в первой строке.
- Приложение-источник — во второй: `Mozilla Firefox`, `Spotify`,
  `Яндекс Музыка`, `Microsoft Edge` и т.д.
- Логотип `island_logo` и таймер воспроизведения.
- На паузе таймер скрывается.
- Без медиа показывается карточка «Ожидание медиа / DOROGOY ISLAND».

Включить или выключить можно:

- кнопкой **RPC** в правом нижнем углу медиапанели;
- пунктом **Discord Rich Presence** в меню трея.

Состояние сохраняется между запусками. Для работы Rich Presence должен быть
запущен Discord.

### Приватный режим

Если медиа играет в приватном окне браузера, DOROGOY ISLAND не показывает
трек ни в острове, ни в Discord. Поддерживаются:

- Firefox (`PrivateBrowsingAUMID` и «Приватный просмотр»);
- Chrome, Edge, Brave, Opera, Vivaldi (`Incognito` / `InPrivate`).

В трее на время приватного режима отображается
`Discord RPC: приватный режим`.

## Управление

| Действие | Что делает |
| --- | --- |
| Наведение на капсулу | Раскрывает остров |
| Клик по обложке/панели | Переключает медиа и показатели системы |
| Клик или перетаскивание по нижней полосе | Перемотка трека |
| Колесо мыши | Громкость |
| `Shift` + колесо | Точная настройка громкости |
| Клик по динамику в уведомлении | Mute |
| `Ctrl+Alt+Space` | Показать или скрыть остров |
| Правый клик по значку в трее | Меню приложения |

## Приватность

- Приложение работает локально и не имеет телеметрии.
- Discord Rich Presence использует только локальный IPC Discord.
- Сетевые запросы для Rich Presence не выполняются.
- Логи и настройки лежат в `%LOCALAPPDATA%\SmartIsland`.
- В репозитории нет токенов и секретов.

Discord Application ID `1572660678789959893` и ассет `island_logo` принадлежат
автору проекта. Если вы делаете форк и хотите собственное имя в Discord,
задайте переменную окружения `SMART_ISLAND_DISCORD_CLIENT_ID` со своим
Application ID.

## Требования

- Windows 10 версии 1809+ или Windows 11 (64-бит).
- Python 3.11 или 3.12 — только для запуска из исходников.
- Для сборки установщика — [Inno Setup 6](https://jrsoftware.org/isinfo.php).

## Запуск из исходников

```bat
py -3.11 -m pip install -r requirements.txt
py -3.11 main.py
```

Без окна консоли:

```bat
pyw -3.11 main.py
```

## Сборка

### Portable exe

```bat
build_exe.bat
```

Результат:

```text
dist\SmartIsland.exe
```

Скрипт устанавливает зависимости, генерирует `assets\smart_island.ico` и
собирает один файл через `SmartIsland.spec` (`--onefile --noconsole`).

### Установщик

```bat
build_installer.bat
```

Результат:

```text
dist\installer\DOROGOY-ISLAND-Setup-1.0.0.exe
```

Установщик собирается Inno Setup 6 и ставит приложение без прав
администратора. Он создаёт ярлыки, опциональный автозапуск и деинсталлятор.
Настройки в `%LOCALAPPDATA%\SmartIsland` при удалении сохраняются.

### GitHub Actions

При пуше тега `v*` workflow `.github/workflows/release.yml` собирает portable
exe и установщик, затем прикрепляет их к GitHub Release.

## Структура проекта

| Файл | Назначение |
| --- | --- |
| `main.py` | Точка входа, трей, автозагрузка, единственный экземпляр, журналирование |
| `island_widget.py` | Окно-капсула, отрисовка, анимации, drag-and-drop и уведомления |
| `system_monitors.py` | Медиа, громкость, CPU/RAM, USB, полноэкранный режим, приватный режим |
| `discord_presence.py` | Discord Rich Presence: трек, источник, логотип и таймер |
| `app_state.py` | JSON-хранилище состояния приложения |
| `SmartIsland.spec` | Конфигурация PyInstaller |
| `version_info.txt` | Версия и свойства exe |
| `installer/DOROGOY-ISLAND.iss` | Установщик Inno Setup |
| `scripts/create_icon.py` | Генерация `assets/smart_island.ico` |
| `scripts/create_previews.py` | Превью для README |
| `build_exe.bat` | Сборка portable exe |
| `build_installer.bat` | Сборка установщика |
| `requirements.txt` | Зависимости Python |

## Журнал и устранение неполадок

Журнал:

```text
%LOCALAPPDATA%\SmartIsland\smart_island.log
```

### Discord не найден

- Убедитесь, что Discord запущен.
- Проверьте статус в меню трея: `Discord: подключено`.
- Если статус `не найден`, перезапустите Discord или само приложение.

### Не отображается медиа

- В Windows должен быть активный медиасеанс: браузер, Spotify, Яндекс Музыка
  или другой плеер.
- некоторые приложения не отдают метаданные в Windows Media Control.

### Горячая клавиша не работает

`Ctrl+Alt+Space` может быть занята другой программой. В этом случае в трее
будет пункт «Горячая клавиша недоступна», а остров можно открыть мышью.

### SmartScreen и антивирусы

Установщик и exe не подписаны. SmartScreen может предупредить о неизвестном
издателе, а антивирус — отреагировать на PyInstaller-упаковку. Это ложное
срабатывание; исходный код открыт, сборка воспроизводится через
`build_exe.bat`.

## Лицензия

Проект распространяется под **GNU General Public License v3.0**. Подробности:
[LICENSE](LICENSE).

Сторонние библиотеки и их лицензии: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

PyQt6 используется по GPLv3. Если вам нужна другая лицензия, потребуется
коммерческая лицензия PyQt6 или переход на PySide6.

## Автор

George5556 — [github.com/George5556](https://github.com/George5556)
