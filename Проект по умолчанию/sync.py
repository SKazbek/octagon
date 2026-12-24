#!/usr/bin/env python3
"""CLI синхронизации данных ОКТАГОН с официальным сайтом UFC.com.

Примеры:
    python sync.py full                  # всё: рейтинги, события, каталог, профили рейтинговых бойцов
    python sync.py quick                 # быстро: рейтинги, события и устаревшие профили
    python sync.py roster                # только каталог бойцов
    python sync.py rankings              # только рейтинги
    python sync.py events                # только события и карды
    python sync.py fighter islam-makhachev
    python sync.py status
"""

from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime

from app import sync_service
from app.constants import division_ru
from app.db import connect, get_all_meta, init_db


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def command_status() -> int:
    init_db()
    conn = connect()
    try:
        meta = get_all_meta(conn)
        total = conn.execute("SELECT COUNT(*) AS c FROM athletes").fetchone()["c"]
        detailed = conn.execute(
            "SELECT COUNT(*) AS c FROM athletes WHERE detail_synced_at IS NOT NULL"
        ).fetchone()["c"]
        ranked = conn.execute("SELECT COUNT(DISTINCT athlete_slug) AS c FROM rankings").fetchone()["c"]
        ranking_rows = conn.execute("SELECT COUNT(*) AS c FROM rankings").fetchone()["c"]
        with_fights = conn.execute(
            "SELECT COUNT(DISTINCT athlete_slug) AS c FROM fighter_fights"
        ).fetchone()["c"]
        fights = conn.execute("SELECT COUNT(*) AS c FROM fighter_fights").fetchone()["c"]
        events = conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
        event_fights = conn.execute("SELECT COUNT(*) AS c FROM event_fights").fetchone()["c"]
        upcoming = conn.execute("SELECT COUNT(*) AS c FROM events WHERE status = 'upcoming'").fetchone()["c"]
        past = conn.execute("SELECT COUNT(*) AS c FROM events WHERE status = 'past'").fetchone()["c"]

        print("ОКТАГОН — состояние базы данных")
        print("-" * 46)
        print(f"Бойцов в базе:              {total}")
        print(f"  с подробным профилем:     {detailed}")
        print(f"  с историей боёв в UFC:    {with_fights} (боёв: {fights})")
        print(f"Позиций в рейтингах:        {ranking_rows} (уникальных бойцов: {ranked})")
        print(f"Событий:                    {events} (предстоящих: {upcoming}, прошедших: {past})")
        print(f"Боёв в кардах событий:      {event_fights}")
        print("-" * 46)
        for key, label in (
            ("roster_synced_at", "Каталог бойцов"),
            ("rankings_synced_at", "Рейтинги"),
            ("events_synced_at", "События"),
            ("last_full_sync_at", "Полная синхронизация"),
            ("last_quick_sync_at", "Быстрая синхронизация"),
            ("last_sync_finished_at", "Последнее завершение"),
        ):
            value = meta.get(key)
            print(f"{label + ':':<28} {value or '—'}")

        recent_failures = conn.execute(
            "SELECT scope, started_at, message FROM sync_log WHERE status = 'error' ORDER BY id DESC LIMIT 5"
        ).fetchall()
        if recent_failures:
            print("-" * 46)
            print("Последние ошибки синхронизации:")
            for row in recent_failures:
                print(f"  {row['started_at']}  {row['scope']}: {(row['message'] or '')[:140]}")
        return 0
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sync.py",
        description="Синхронизация базы ОКТАГОН с официальным сайтом UFC.com",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="quick",
        choices=["full", "quick", "roster", "rankings", "events", "fighter", "status"],
        help="что синхронизировать (по умолчанию: quick)",
    )
    parser.add_argument("slug", nargs="?", help="slug бойца для команды fighter")
    parser.add_argument("--workers", type=int, default=5, help="число параллельных загрузок (по умолчанию 5)")
    parser.add_argument("--pages", type=int, default=None, help="ограничить число страниц каталога (для отладки)")
    parser.add_argument(
        "--force-details",
        action="store_true",
        help="в режиме quick принудительно обновить профили всех рейтинговых бойцов",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    args = build_parser().parse_args(argv)
    workers = max(1, min(int(args.workers), 10))
    init_db()

    try:
        if args.command == "status":
            return command_status()

        if args.command == "full":
            summary = sync_service.sync_all(mode="full", workers=workers, progress=log)
            log(f"Итог: {summary}")
            return 0

        if args.command == "quick":
            summary = sync_service.sync_all(
                mode="quick",
                workers=workers,
                progress=log,
                refresh_ranked_details=args.force_details,
            )
            log(f"Итог: {summary}")
            return 0

        if args.command == "roster":
            conn = connect()
            try:
                result = sync_service.sync_roster(conn, workers=workers, progress=log, page_limit=args.pages)
            finally:
                conn.close()
            log(f"Итог: {result}")
            return 0

        if args.command == "rankings":
            conn = connect()
            try:
                result = sync_service.sync_rankings(conn, progress=log)
            finally:
                conn.close()
            log(f"Итог: {result}")
            return 0

        if args.command == "events":
            conn = connect()
            try:
                result = sync_service.sync_events(conn, workers=workers, progress=log)
            finally:
                conn.close()
            log(f"Итог: {result}")
            return 0

        if args.command == "fighter":
            if not args.slug:
                print("Укажите slug бойца: python sync.py fighter islam-makhachev", file=sys.stderr)
                return 2
            detail = sync_service.refresh_fighter(args.slug, progress=log)
            log(
                f"Готово: {detail['name']} — {detail.get('record_raw')}, "
                f"боёв в UFC: {len(detail.get('fights') or [])}, дивизион: {division_ru(detail.get('division'))}"
            )
            return 0

        return 2
    except KeyboardInterrupt:
        log("Прервано пользователем.")
        return 130
    except Exception as exc:  # noqa: BLE001
        log(f"ОШИБКА: {exc}")
        if "--debug" in (argv if argv is not None else sys.argv):
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
