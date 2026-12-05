[![CI][ci-shield]][ci-url]
[![PyPI][pypi-shield]][pypi-url]
[![Python 3.10+][python-shield]][python-url]
[![GPL-3.0-only][license-shield]][license]

[English][readme-en] | [Türkçe][readme-tr] | **Русский**

# SiopeChat

[Репозиторий][repository] · [История изменений][changelog] · [Последний выпуск][releases] · [Лицензия GPL-3.0][license]

**Веб-чаты ChatGPT, Gemini, Claude и Grok в одном терминале.**

Держите чаты и проекты под рукой, а когда нужно сравнить ответы, откройте их рядом.

> SiopeChat — независимый клиент для веб-чатов. Он использует действующий сеанс браузера и не требует ключа API. Приложение не подключается к официальным API для разработчиков и не запускает агентов для работы с кодом, таких как Codex, Claude Code или Google Antigravity CLI. Доступ к моделям и лимиты определяются вашим аккаунтом.

[Установка][install] · [Обновления][updates] · [Подключение аккаунта][account] · [Сравнение провайдеров][providers] · [Производительность][performance] · [Зависимости][dependencies]

## Установка

Понадобится Python 3.10 или новее (кроме установщика Windows `.msi`, который уже включает Python) и терминал с поддержкой Unicode.

**Рекомендуемый способ (Linux / macOS / Windows — PyPI)**

```sh
uv tool install siopechat
# или через pipx:
pipx install siopechat
# или через pip:
python -m pip install -U siopechat
```

Запуск:

```sh
siopechat
```

**macOS (Homebrew)**

```sh
brew install TahsinCr/tap/siopechat
```

**Windows (`winget` или `.msi` — Python не требуется)**

```powershell
winget install TahsinCr.SiopeChat
```

Или скачайте `siopechat-<версия>-win-x64.msi` со страницы [Последний выпуск][releases], установите и запустите `siopechat` в Windows Terminal.

**Из исходного кода**

```sh
git clone https://github.com/TahsinCr/siopechat.git
cd siopechat
uv sync
uv run siopechat
```

Для проверки обновлений используйте `/update` (для `uv tool`, `pipx` и `pip` в Linux/macOS доступно автообновление через `/update apply`).

## Подключение аккаунта

1. Войдите в аккаунт провайдера в последнем использованном профиле браузера по умолчанию.
2. В SiopeChat выполните `/auth` для автоматического импорта сеанса из браузера по умолчанию, `/auth login <провайдер>` для входа через временное окно браузера или `/account-add <имя> <провайдер> <путь_к_cookies>` для загрузки JSON-cookie.
3. Выполните `/account-verify <аккаунт>` для проверки актуальности сеанса и автоматического обновления.

## Возможности

- **Многопанельное рабочее пространство.** Открывайте до 9 горизонтальных или вертикальных панелей рядом, просматривайте детали в правой боковой панели (`Ctrl+B`) и восстанавливайте макет при перезапуске.
- **Аккаунты и модели.** Выбирайте отдельный аккаунт (`F3`), модель (`Ctrl+N`) и уровень размышления (`Ctrl+E`) для каждой панели.
- **Потоковые ответы и ветвление.** Выбирайте ответы (`Ctrl+S`), редактируйте запросы, повторяйте генерацию или открывайте ветку в соседней панели (`/branch-split`) без остановки активного потока.
- **Проекты и блокноты.** Работайте с проектами ChatGPT и Claude, блокнотами Gemini и пространствами Grok: управляйте инструкциями, файлами и переносом чатов.
- **Поиск, история и загрузки.** Ищите по чатам, сообщениям, источникам и артефактам (`Ctrl+F`), экспортируйте в Markdown/JSON и скачивайте файлы и изображения.

## Возможности провайдеров

| В SiopeChat | ChatGPT | Gemini | Claude | Grok |
| --- | --- | --- | --- | --- |
| Потоковые ответы, история чатов и выбор модели | Да | Да | Да | Да |
| Выбор уровня рассуждений | Поддерживаемые модели | Поддерживаемые модели | Поддерживаемые модели | — |
| Редактирование сообщений и повтор ответа | Да | Да | Да | Да |
| Ветвление чата | Да | Да | — | — |
| Временные чаты или режим инкогнито | Да | Да | Вне проектов | Вне рабочих пространств |
| Проекты | Проекты | Блокноты Gemini | Проекты | Рабочие пространства |
| Инструкции, текстовые и файловые источники проекта | Да | Да | Да | Да |
| Перенос существующего чата в проект | Да | — | Да | Да |
| Вложения в чате | Да | Да | Да | Да |

Таблица описывает возможности, доступные через SiopeChat. Доступ к моделям, возможность редактирования сообщения и типы вложений зависят от провайдера, аккаунта и чата. Прочерк означает, что SiopeChat не предлагает эту функцию для данного провайдера.

## Производительность

При открытии сохранённого чата [SiopeChat Backend][siopechat-backend] мгновенно загружает локальную историю из SQLite WAL (`siopechat.sqlite3`), а в фоне синхронизирует только изменившиеся чаты и каталоги (diff-sync). Состояние открытых чатов ограничено LRU-кэшем и выгружается из памяти сразу при переключении или закрытии панели.

В интерфейсе Textual сразу отрисовываются только видимые в окне сообщения, остальные подготавливаются в фоне; при смене чата или `/chat-close` кэши рендера немедленно очищаются, а крупные блоки ответа плавно выводятся шагами ~45 мс без искажения реального расчёта `tok/s`.

## Обновления

При запуске SiopeChat в фоне проверяет наличие новой версии на PyPI и уведомляет об обновлении. Команда `/update` внутри приложения показывает текущую и последнюю версии, определённый способ установки (`SIOPECHAT_INSTALL_METHOD` или автоопределение) и команду обновления:

- **`uv tool` / `pipx` / `pip` (Linux и macOS):** выполните `/update apply` внутри SiopeChat (или `uv tool upgrade siopechat` / `pipx upgrade siopechat` / `python -m pip install -U siopechat`).
- **macOS (Homebrew):** `brew upgrade siopechat`
- **Windows (`winget` / `.msi`):** `winget upgrade TahsinCr.SiopeChat` или установите свежий `.msi` со страницы [Последний выпуск][releases].

## Основные сочетания клавиш

| Сочетание | Действие |
| --- | --- |
| **Enter / Shift+Enter** | Отправить сообщение / Вставить новую строку |
| **Ctrl+N / Ctrl+E** | Выбор модели или уровня размышления |
| **Ctrl+O / Ctrl+T / Ctrl+X t / Ctrl+W** | Открыть, новый, временный или закрыть чат |
| **Ctrl+P** | Создать новый чат внутри проекта |
| **Ctrl+X h / Ctrl+X v / Ctrl+X w** | Разделить по горизонтали/вертикали или закрыть панель |
| **Ctrl+X 1..9 / Alt+Стрелка** | Переключение панели по номеру или направлению |
| **Ctrl+B** | Показать/скрыть правую боковую панель |
| **Ctrl+S / Ctrl+F** | Выбор ответа / Поиск по чатам, сообщениям и источникам |
| **F1 / F2 / F3** | Открыть `/help`, `/shortcut` или `/account-list` |

Если терминал передаёт **Shift+Enter** как обычный **Enter**, используйте **Ctrl+J** для новой строки. В macOS **Command** может заменить **Ctrl**, если терминал передаёт это сочетание приложению.

Язык переключается командой `/lang` (`en`, `tr`, `ru`), а клавиши настраиваются через `/shortcut-edit`.

## Локальные данные

SiopeChat хранит историю и метаданные в `siopechat.sqlite3` в стандартных каталогах config/data/cache вашей ОС и сохраняет загрузки в `<Загрузки ОС>/SiopeChat`. Все пути можно переопределить через `SIOPECHAT_HOME` (портативный режим) или переменные `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR`, `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR` и `SIOPECHAT_SESSIONS_DIR`. Скрипты репозитория (`siopechat.sh` / `siopechat.ps1`) по умолчанию задают `SIOPECHAT_PORTABLE=1`. Поддерживаемые временные чаты не сохраняются в локальном архиве.

## Зависимости

- [SiopeChat Backend][siopechat-backend] · Асинхронные сервисы приложения, архив SQLite WAL, системные каталоги и проверка обновлений
- [Textual][textual] · Многопанельный интерфейс терминала, сочетания клавиш, выделение мышью и отображение Markdown
- [FlowCoord][flowcoord] · Области фоновых задач и координация жизненного цикла
- [orjson][orjson] · Быстрая сериализация JSON для настроек, локализации и экспорта

[ci-shield]: https://img.shields.io/github/actions/workflow/status/TahsinCr/siopechat/ci.yml?branch=main&style=for-the-badge&label=CI
[ci-url]: https://github.com/TahsinCr/siopechat/actions/workflows/ci.yml?query=branch%3Amain
[pypi-shield]: https://img.shields.io/pypi/v/siopechat?style=for-the-badge&logo=pypi&logoColor=white
[pypi-url]: https://pypi.org/project/siopechat/
[python-shield]: https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/downloads/
[license-shield]: https://img.shields.io/badge/license-GPL--3.0--only-blue.svg?style=for-the-badge
[readme-en]: README.md
[readme-tr]: README-TR.md
[repository]: https://github.com/TahsinCr/siopechat
[changelog]: CHANGELOG.md
[releases]: https://github.com/TahsinCr/siopechat/releases/latest
[license]: LICENSE
[siopechat-backend]: https://github.com/TahsinCr/siopechat-backend
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[orjson]: https://github.com/ijl/orjson
[install]: #установка
[account]: #подключение-аккаунта
[providers]: #возможности-провайдеров
[performance]: #производительность
[updates]: #обновления
[dependencies]: #зависимости
