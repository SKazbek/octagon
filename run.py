#!/usr/bin/env python3
"""Запуск сайта «ОКТАГОН» и фоновой синхронизации с UFC.com.

    python run.py                 # http://127.0.0.1:5000 + автосинхронизация
    python run.py --port 8080
    python run.py --no-autosync   # только веб-сервер
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from datetime import datetime

from app.db import db_path, init_db
from app.web import create_app


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def _log(message: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


def _scheduler_loop(stop_event: threading.Event, interval_hours: float, initial_delay: float) -> None:
    """Периодически подтягивает устаревшие данные (рейтинги, события, профили)."""
    from app import sync_service

    if stop_event.wait(initial_delay):
        return
    while not stop_event.is_set():
        try:
            _log("Автосинхронизация: проверяю актуальность данных…")
            result = sync_service.sync_due(progress=_log)
            if result:
                _log(f"Автосинхронизация завершена: {list(result.keys())}")
            else:
                _log("Автосинхронизация: всё актуально.")
        except Exception as exc:  # noqa: BLE001
            _log(f"Автосинхронизация: ошибка — {exc}")
        if stop_event.wait(max(0.25, interval_hours) * 3600):
            break


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Веб-сервер ОКТАГОН — база бойцов UFC")
    parser.add_argument("--host", default=os.environ.get("OCTAGON_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("OCTAGON_PORT", "5000")))
    parser.add_argument("--debug", action="store_true", help="режим отладки Flask (без перезагрузчика)")
    parser.add_argument("--no-autosync", action="store_true", help="отключить фоновую синхронизацию")
    parser.add_argument(
        "--sync-interval",
        type=float,
        default=float(os.environ.get("OCTAGON_SYNC_INTERVAL_HOURS", "6")),
        help="интервал фоновой проверки данных в часах (по умолчанию 6)",
    )
    parser.add_argument(
        "--sync-delay",
        type=float,
        default=float(os.environ.get("OCTAGON_SYNC_DELAY_SECONDS", "90")),
        help="задержка перед первой фоновой проверкой в секундах (по умолчанию 90)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    args = build_parser().parse_args(argv)
    logging.getLogger("werkzeug").setLevel(logging.INFO)

    init_db()
    app = create_app()

    stop_event = threading.Event()
    autosync = not args.no_autosync and os.environ.get("OCTAGON_AUTOSYNC", "1") != "0"
    if autosync:
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(stop_event, args.sync_interval, args.sync_delay),
            name="octagon-autosync",
            daemon=True,
        )
        thread.start()

    port = int(os.environ.get("PORT", args.port))
    url = f"http://{args.host}:{port}"
    print("=" * 62)
    print("  ОКТАГОН — база бойцов UFC")
    print(f"  Сайт:        {url}")
    print(f"  База данных: {db_path()}")
    print(f"  Порт:        {port}")
    print(f"  Автосинхр.:  {'вкл., каждые ' + str(args.sync_interval) + ' ч' if autosync else 'выкл.'}")
    print("  Остановка:   Ctrl+C")
    print("=" * 62)

    try:
        app.run(host=args.host, port=port, debug=args.debug, use_reloader=False, threaded=True)
    except KeyboardInterrupt:
        _log("Сервер остановлен пользователем.")
    finally:
        stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
