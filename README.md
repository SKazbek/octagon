# ОКТАГОН — база бойцов UFC

Веб-сайт для просмотра актуальных данных по бойцам UFC, рейтингам и событиям.

## Возможности

- **Кatalog бойцов**: поиск, фильтрация по дивизионам, пагинация
- **Профили бойцов**: подробная статистика, биография, история боев в UFC
- **Рейтинги**: P4P и дивизионные рейтинги с историей изменений
- **События (UFC)**: предстоящие турниры и последние прошедшие события с кардами боев
- **JSON API**: `/api/meta`, `/api/search`, `/api/fighters`, `/api/fighters/<slug>`, `/api/rankings`, `/api/events`, `/api/events/<slug>`, `/healthz`
- **CLI синхронизация**: `sync.py` для обновления данных с официального сайта UFC.com
- **Фоновая синхронизация**: автоматическая проверка актуальности данных (каждые 6 часов по умолчанию)
- **Избранные бойцы**: сохранение в localStorage браузера
- **Обратный отсчет**: до начала событий

## Структура проекта

```
octagon/
├── app/
│   ├── __init__.py         # Фабрика Flask-приложения
│   ├── constants.py        # Деления, переводы, алиасы, transliteration
│   ├── db.py               # Schema SQLite + helpers (WAL mode)
│   ├── data.py             # View-model builders для всех страниц
│   ├── ufc_source.py       # Парсеры HTML с ufc.com
│   ├── sync_service.py     # Фоновая синхронизация, TTL-кэширование
│   └── ...
├── static/
│   ├── css/
│   │   ├── base.css        # Переменные, общие стили, верстка
│   │   ├── home.css        # Главная страница
│   │   ├── fighters.css    # Каталог бойцов
│   │   ├── fighter.css     # Профили бойцов
│   │   ├── rankings.css    # Рейтинги
│   │   └── events.css      # События
│   ├── fonts/              # Google Fonts (Oswald, Manrope) — woff2
│   │   ├── fonts.css
│   │   ├── oswald-cyrillic.woff2
│   │   ├── oswald-latin.woff2
│   │   ├── oswald-latin-ext.woff2
│   │   ├── manrope-cyrillic.woff2
│   │   ├── manrope-latin.woff2
│   │   └── manrope-latin-ext.woff2
│   ├── js/
│   │   └── app.js          # Поиск, избранное, countdown, мобильное меню
│   └── img/
│       └── favicon.svg
├── data/
│   └── octagon.db          # SQLite база данных (WAL режим)
├── run.py                  # Точка входа: Flask + autosync scheduler
├── sync.py                 # CLI: full|quick|roster|rankings|events|fighter|status
├── start.bat               # Запуск: python -X utf8 run.py
└── sync.bat                # CLI синхронизация
```

## Установка и запуск

### Требования

- Python 3.13+
- pip-пакеты (см. `requirements.txt`):
  - `flask`, `requests`, `beautifulsoup4`, `lxml`, `tzdata`

### Запуск веб-сервера

```bash
# Вариант 1: double-click или двойной клик start.bat
start.bat

# Вариант 2: ручной запуск
python -X utf8 run.py
# или
python run.py --port 8080 --no-autosync
```

По умолчанию сайт будет доступен по адресу: **http://127.0.0.1:5000**

#### Параметры запуска run.py

| Параметр | По умолчанию | Описание |
|----------|-------------|----------|
| `--host` | `127.0.0.1` | Хост сервера |
| `--port` | `5000` | Порт сервера |
| `--debug` | — | Режим отладки Flask (без перезагрузчика) |
| `--no-autosync` | — | Отключить фоновую синхронизацию |
| `--sync-interval` | `6` | Интервал проверки данных (часы) |
| `--sync-delay` | `90` | Задержка перед первой проверкой (секунды) |

#### Фоновая синхронизация

Сервер запускает отдельный поток, который каждые N часов (по умолчанию 6) проверяет, устарели ли данные, и при необходимости обновляет:
- Рейтинги (TTL: 6 ч)
- События (TTL: 6 ч)
- Каталог бойцов (TTL: 24 ч)
- Подробные профили рейтинговых бойцов (TTL: 12 ч)

Переменные окружения:
- `OCTAGON_HOST` — хост
- `OCTAGON_PORT` — порт
- `OCTAGON_SYNC_INTERVAL_HOURS` — интервал sync
- `OCTAGON_SYNC_DELAY_SECONDS` — задержка старта
- `OCTAGON_AUTOSYNC` — `0` или `1` (вкл/выкл)

### CLI синхронизация

```bash
# Полная синхронизация (всё: рейтинги, события, каталог, профили)
python sync.bat full

# Быстрая синхронизация (рейтинги, события, профили рейтинговых бойцов)
python sync.bat quick

# Только каталог бойцов
python sync.bat roster

# Только рейтинги
python sync.bat rankings

# Только события и карды
python sync.bat events

# Обновить профиль одного бойца
python sync.bat fighter islam-makhachev

# Проверить состояние базы
python sync.bat status
```

#### Windows Task Scheduler для авто-поддержки

Создайте задание, которое запускает `sync.bat quick` по расписанию (например, раз в 6 часов), чтобы данные обновлялись даже когда веб-сервер выключен.

### robots.txt caveat

В `robots.txt` на ufc.com прописано:
```
Disallow: /athletes/all?*
Crawl-delay: 15
```

Для продакшена рекомендуется полагаться на официальные/лицензионные источники данных с разрешением.

## API endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /` | Главная страница |
| `GET /fighters` | Каталог бойцов с поиском и фильтрами |
| `GET /fighters/<slug>` | Профиль бойца |
| `GET /rankings` | Рейтинги (P4P + дивизионы) |
| `GET /events` | Список событий |
| `GET /events/<slug>` | Детальная страница события |
| `GET /api/meta` | Статус базы (для health checks) |
| `GET /api/search?q=...` | Поиск бойцов (акцент insensitive) |
| `GET /api/fighters?q=...` | API каталог бойцов |
| `GET /api/fighters/<slug>` | API профиль бойца |
| `GET /api/rankings` | API рейтинги |
| `GET /api/events` | API события |
| `GET /api/events/<slug>` | API деталь события |
| `GET /healthz` | Health check |

## Обратная совместимость и лицензия

- Данные взяты с официального сайта UFC.com (ufc.com)
- При использовании в producción рекомендуется иметь официальное разрешение на сбор иdisplay данных
- Интерфейс на русском языке, имена бойцов сохраняются на латинице
- Бренд «ОКТАГОН» — оригинальное название, копирование Sherdog не предусмотрено