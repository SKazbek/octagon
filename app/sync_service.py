"""Синхронизация данных UFC.com с локальной базой SQLite."""

from __future__ import annotations

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from . import ufc_source
from .constants import aliases_for, build_search_key, ranking_group_info
from .db import (
    connect,
    finish_sync_log,
    get_meta,
    init_db,
    set_meta,
    start_sync_log,
    utc_now,
)

ProgressFn = Callable[[str], None]

DETAIL_TTL_HOURS = 12
EVENT_TTL_HOURS = 6
RANKINGS_TTL_HOURS = 6
ROSTER_TTL_HOURS = 24

_slug_locks_guard = threading.Lock()
_slug_locks: dict[str, threading.Lock] = {}


def _silent(_: str) -> None:
    pass


def _slug_lock(slug: str) -> threading.Lock:
    with _slug_locks_guard:
        lock = _slug_locks.get(slug)
        if lock is None:
            lock = threading.Lock()
            _slug_locks[slug] = lock
        return lock


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def is_stale(value: str | None, ttl_hours: float) -> bool:
    parsed = _parse_iso(value)
    if parsed is None:
        return True
    return datetime.now(timezone.utc) - parsed > timedelta(hours=ttl_hours)


# ---------------------------------------------------------------------------
# Бойцы: базовые карточки
# ---------------------------------------------------------------------------

_ROSTER_UPSERT = """
INSERT INTO athletes (
    slug, name, search_key, nickname, division, record_raw,
    wins, losses, draws, image_url, profile_url, listing_synced_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(slug) DO UPDATE SET
    name = excluded.name,
    search_key = excluded.search_key,
    nickname = COALESCE(excluded.nickname, athletes.nickname),
    division = COALESCE(excluded.division, athletes.division),
    record_raw = COALESCE(excluded.record_raw, athletes.record_raw),
    wins = COALESCE(excluded.wins, athletes.wins),
    losses = COALESCE(excluded.losses, athletes.losses),
    draws = COALESCE(excluded.draws, athletes.draws),
    image_url = COALESCE(excluded.image_url, athletes.image_url),
    profile_url = excluded.profile_url,
    listing_synced_at = excluded.listing_synced_at,
    updated_at = excluded.updated_at
"""


def _upsert_roster_cards(conn, cards: Iterable[dict[str, Any]], now: str) -> int:
    count = 0
    for card in cards:
        slug = card.get("slug")
        name = card.get("name")
        if not slug or not name:
            continue
        nickname = card.get("nickname")
        search_key = build_search_key(name, nickname, slug, aliases_for(slug))
        conn.execute(
            _ROSTER_UPSERT,
            (
                slug,
                name,
                search_key,
                nickname,
                card.get("division"),
                card.get("record_raw"),
                card.get("wins") if card.get("wins") is not None else 0,
                card.get("losses") if card.get("losses") is not None else 0,
                card.get("draws") if card.get("draws") is not None else 0,
                card.get("image_url"),
                card.get("profile_url") or f"{ufc_source.BASE_URL}/athlete/{slug}",
                now,
                now,
            ),
        )
        count += 1
    return count


def sync_roster(
    conn=None,
    *,
    workers: int = 5,
    progress: ProgressFn = _silent,
    page_limit: int | None = None,
) -> dict[str, Any]:
    """Синхронизирует каталог бойцов с /athletes/all (постранично)."""
    own_conn = conn is None
    if own_conn:
        init_db()
        conn = connect()
    log_id = start_sync_log(conn, "roster")
    try:
        progress("Каталог бойцов: загружаю первую страницу…")
        first_html = ufc_source.fetch_athletes_page(0)
        first_cards, total = ufc_source.parse_athletes_listing(first_html)
        if not first_cards:
            raise ufc_source.SourceError("Не удалось разобрать список бойцов")
        page_size = len(first_cards)
        if total:
            pages = math.ceil(total / page_size) + 1
        else:
            pages = 300
        if page_limit is not None:
            pages = min(pages, page_limit)
        progress(f"Каталог бойцов: всего ~{total or '?'}, страниц к загрузке: {pages - 1}")

        now = utc_now()
        with conn:
            _upsert_roster_cards(conn, first_cards, now)

        results: dict[int, list[dict[str, Any]]] = {}
        failed_pages: list[int] = []
        done = 1

        def load(page: int):
            return page, ufc_source.parse_athletes_listing(ufc_source.fetch_athletes_page(page))[0]

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(load, page): page for page in range(1, pages)}
            for future in as_completed(futures):
                page = futures[future]
                try:
                    _, cards = future.result()
                    results[page] = cards
                except Exception as exc:  # noqa: BLE001 - фиксируем и продолжаем
                    failed_pages.append(page)
                    progress(f"Каталог: ошибка страницы {page}: {exc}")
                done += 1
                if done % 25 == 0 or done == pages:
                    progress(f"Каталог бойцов: {done}/{pages} страниц")

        if results:
            with conn:
                for page in sorted(results):
                    _upsert_roster_cards(conn, results[page], utc_now())

        count = conn.execute("SELECT COUNT(*) AS c FROM athletes WHERE listing_synced_at IS NOT NULL").fetchone()["c"]
        set_meta(conn, "roster_synced_at", utc_now())
        set_meta(conn, "roster_total", str(count))
        conn.commit()
        finish_sync_log(
            conn,
            log_id,
            "ok" if not failed_pages else "partial",
            f"cards={count}, pages={pages - 1}, failed_pages={failed_pages}",
        )
        return {"fighters": count, "pages": pages - 1, "failed_pages": failed_pages}
    except Exception as exc:
        finish_sync_log(conn, log_id, "error", str(exc))
        raise
    finally:
        if own_conn:
            conn.close()


# ---------------------------------------------------------------------------
# Рейтинги
# ---------------------------------------------------------------------------

def _upsert_minimal_athlete(
    conn,
    slug: str,
    name: str,
    image: str | None,
    division: str | None,
    now: str,
) -> None:
    search_key = build_search_key(name, None, slug, aliases_for(slug))
    existing = conn.execute("SELECT slug FROM athletes WHERE slug = ?", (slug,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE athletes SET name = ?, image_url = COALESCE(image_url, ?), "
            "division = COALESCE(division, ?), search_key = CASE "
            "WHEN search_key IS NULL OR search_key = '' THEN ? ELSE search_key END, "
            "profile_url = COALESCE(profile_url, ?) WHERE slug = ?",
            (name, image, division, search_key, f"{ufc_source.BASE_URL}/athlete/{slug}", slug),
        )
    else:
        conn.execute(
            "INSERT INTO athletes(slug, name, search_key, division, image_url, profile_url, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (slug, name, search_key, division, image, f"{ufc_source.BASE_URL}/athlete/{slug}", now),
        )


def sync_rankings(conn=None, *, progress: ProgressFn = _silent) -> dict[str, Any]:
    """Обновляет официальные рейтинги UFC (P4P и дивизионы)."""
    own_conn = conn is None
    if own_conn:
        init_db()
        conn = connect()
    log_id = start_sync_log(conn, "rankings")
    try:
        progress("Рейтинги: загружаю ufc.com/rankings…")
        groups = ufc_source.parse_rankings(ufc_source.fetch_rankings_html())
        now = utc_now()
        inserted = 0
        with conn:
            conn.execute("DELETE FROM rankings")
            position = 0
            for group in groups:
                meta = ranking_group_info(group["name"])
                rows: list[dict[str, Any]] = []
                if group.get("champion"):
                    champ = group["champion"]
                    rows.append(
                        {
                            "rank": 0,
                            "slug": champ["slug"],
                            "name": champ["name"],
                            "image": champ.get("image"),
                            "change_raw": None,
                            "change_delta": None,
                            "change_label": None,
                            "is_champion": 1,
                        }
                    )
                for row in group.get("rows", []):
                    rows.append({**row, "image": None, "is_champion": 0})
                for row in rows:
                    position += 1
                    conn.execute(
                        """
                        INSERT INTO rankings(
                            group_slug, group_name, category, gender, weight_class, rank,
                            athlete_slug, athlete_name, athlete_image, change_raw, change_delta,
                            change_label, is_champion, position, synced_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            meta["slug"],
                            group["name"],
                            meta["category"],
                            meta["gender"],
                            meta["weight_class"],
                            row["rank"],
                            row["slug"],
                            row["name"],
                            row["image"],
                            row.get("change_raw"),
                            row.get("change_delta"),
                            row.get("change_label"),
                            row.get("is_champion", 0),
                            position,
                            now,
                        ),
                    )
                    _upsert_minimal_athlete(
                        conn,
                        row["slug"],
                        row["name"],
                        row.get("image"),
                        meta["weight_class"] if meta["category"] == "division" else None,
                        now,
                    )
                    inserted += 1
        set_meta(conn, "rankings_synced_at", now)
        conn.commit()
        finish_sync_log(conn, log_id, "ok", f"groups={len(groups)}, rows={inserted}")
        progress(f"Рейтинги: обновлено групп {len(groups)}, позиций {inserted}")
        return {"groups": len(groups), "rows": inserted}
    except Exception as exc:
        finish_sync_log(conn, log_id, "error", str(exc))
        raise
    finally:
        if own_conn:
            conn.close()


# ---------------------------------------------------------------------------
# Профили и история боёв
# ---------------------------------------------------------------------------

def _save_detail(conn, detail: dict[str, Any], now: str, *, commit: bool = True) -> int:
    slug = detail["slug"]
    existing = conn.execute("SELECT * FROM athletes WHERE slug = ?", (slug,)).fetchone()
    nickname = existing["nickname"] if existing else None
    search_key = build_search_key(detail["name"], nickname, slug, aliases_for(slug))
    stats = detail.get("stats") or {}
    tags = detail.get("tags") or []
    is_active = detail.get("is_active")
    if is_active is None and existing is not None:
        is_active = existing["is_active"]

    conn.execute(
        """
        INSERT INTO athletes (
            slug, name, search_key, nickname, division, record_raw, wins, losses, draws,
            image_url, profile_url, hero_image_url, status, is_active, age, height_in,
            weight_raw, reach_in, leg_reach_in, place_of_birth, trains_at, fighting_style,
            octagon_debut, win_streak, ko_wins, sub_wins, first_round_finishes, stats_json,
            tags_json, detail_synced_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(slug) DO UPDATE SET
            name = excluded.name,
            search_key = excluded.search_key,
            nickname = COALESCE(excluded.nickname, athletes.nickname),
            division = COALESCE(excluded.division, athletes.division),
            record_raw = COALESCE(excluded.record_raw, athletes.record_raw),
            wins = COALESCE(excluded.wins, athletes.wins),
            losses = COALESCE(excluded.losses, athletes.losses),
            draws = COALESCE(excluded.draws, athletes.draws),
            image_url = COALESCE(excluded.image_url, athletes.image_url),
            profile_url = excluded.profile_url,
            hero_image_url = COALESCE(excluded.hero_image_url, athletes.hero_image_url),
            status = COALESCE(excluded.status, athletes.status),
            is_active = COALESCE(excluded.is_active, athletes.is_active),
            age = excluded.age,
            height_in = excluded.height_in,
            weight_raw = excluded.weight_raw,
            reach_in = excluded.reach_in,
            leg_reach_in = excluded.leg_reach_in,
            place_of_birth = excluded.place_of_birth,
            trains_at = excluded.trains_at,
            fighting_style = excluded.fighting_style,
            octagon_debut = excluded.octagon_debut,
            win_streak = excluded.win_streak,
            ko_wins = excluded.ko_wins,
            sub_wins = excluded.sub_wins,
            first_round_finishes = excluded.first_round_finishes,
            stats_json = excluded.stats_json,
            tags_json = excluded.tags_json,
            detail_synced_at = excluded.detail_synced_at,
            updated_at = excluded.updated_at
        """,
        (
            slug,
            detail["name"],
            search_key,
            nickname,
            detail.get("division"),
            detail.get("record_raw"),
            detail.get("wins"),
            detail.get("losses"),
            detail.get("draws"),
            detail.get("image_url"),
            detail.get("profile_url") or f"{ufc_source.BASE_URL}/athlete/{slug}",
            detail.get("hero_image_url"),
            detail.get("status"),
            is_active,
            detail.get("age"),
            detail.get("height_in"),
            detail.get("weight_raw"),
            detail.get("reach_in"),
            detail.get("leg_reach_in"),
            detail.get("place_of_birth"),
            detail.get("trains_at"),
            detail.get("fighting_style"),
            detail.get("octagon_debut"),
            detail.get("win_streak"),
            detail.get("ko_wins"),
            detail.get("sub_wins"),
            detail.get("first_round_finishes"),
            json.dumps(stats, ensure_ascii=False),
            json.dumps(tags, ensure_ascii=False),
            now,
            now,
        ),
    )

    # Обновляем поисковый ключ, если имя/ник были уточнены.
    conn.execute("UPDATE athletes SET search_key = ? WHERE slug = ?", (search_key, slug))

    if not commit:
        return len(detail.get("fights") or [])

    fights = detail.get("fights") or []
    conn.execute("DELETE FROM fighter_fights WHERE athlete_slug = ?", (slug,))
    for order, fight in enumerate(fights):
        opponent_slug = fight.get("opponent_slug")
        opponent = None
        if opponent_slug:
            opponent = conn.execute(
                "SELECT name, image_url, hero_image_url FROM athletes WHERE slug = ?", (opponent_slug,)
            ).fetchone()
        opponent_name = opponent["name"] if opponent and opponent["name"] else fight.get("opponent_name")
        opponent_image = (
            fight.get("opponent_image")
            or (opponent["image_url"] if opponent else None)
            or (opponent["hero_image_url"] if opponent else None)
        )
        event_name = fight.get("event_name")
        if fight.get("event_slug"):
            event_row = conn.execute(
                "SELECT name FROM events WHERE slug = ?", (fight["event_slug"],)
            ).fetchone()
            if event_row and event_row["name"]:
                event_name = event_row["name"]
        conn.execute(
            """
            INSERT INTO fighter_fights(
                athlete_slug, fight_order, fight_date, date_text, opponent_slug, opponent_name,
                opponent_image, outcome, round, time, method, broadcast, event_slug, event_name,
                event_url, fight_id, corner
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slug,
                order,
                fight.get("fight_date"),
                fight.get("date_text"),
                opponent_slug,
                opponent_name,
                opponent_image,
                fight.get("outcome"),
                fight.get("round"),
                fight.get("time"),
                fight.get("method"),
                fight.get("broadcast"),
                fight.get("event_slug"),
                event_name,
                fight.get("event_url"),
                fight.get("fight_id"),
                fight.get("corner"),
            ),
        )
    return len(fights)


def refresh_fighter(slug: str, conn=None, *, progress: ProgressFn = _silent) -> dict[str, Any]:
    """Загружает свежий профиль одного бойца и сохраняет его."""
    own_conn = conn is None
    if own_conn:
        init_db()
        conn = connect()
    lock = _slug_lock(slug)
    with lock:
        log_id = start_sync_log(conn, f"fighter:{slug}")
        try:
            progress(f"Боец {slug}: загружаю профиль и историю боёв…")
            detail = ufc_source.fetch_athlete_detail(slug)
            with conn:
                count = _save_detail(conn, detail, utc_now())
            finish_sync_log(conn, log_id, "ok", f"fights={count}")
            return detail
        except Exception as exc:
            finish_sync_log(conn, log_id, "error", str(exc))
            raise
        finally:
            if own_conn:
                conn.close()


def enrich_fighters(
    conn,
    slugs: Iterable[str],
    *,
    workers: int = 5,
    ttl_hours: float | None = DETAIL_TTL_HOURS,
    force: bool = False,
    progress: ProgressFn = _silent,
    retry_failed: bool = True,
) -> dict[str, Any]:
    """Обновляет подробные профили для списка slug'ов."""
    slugs = list(dict.fromkeys(slug for slug in slugs if slug))
    selected: list[str] = []
    for slug in slugs:
        row = conn.execute(
            "SELECT detail_synced_at FROM athletes WHERE slug = ?", (slug,)
        ).fetchone()
        ts = row["detail_synced_at"] if row else None
        if force or ttl_hours is None or is_stale(ts, ttl_hours):
            selected.append(slug)

    if not selected:
        progress("Профили бойцов: обновление не требуется")
        return {"updated": 0, "failed": [], "selected": 0}

    progress(f"Профили бойцов: к обновлению {len(selected)}")
    updated = 0
    failed: list[str] = []
    last_tried: dict[str, float] = {}

    def load(slug: str):
        return slug, ufc_source.fetch_athlete_detail(slug)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(load, slug): slug for slug in selected}
        for future in as_completed(futures):
            slug = futures[future]
            try:
                _, detail = future.result()
                with conn:
                    _save_detail(conn, detail, utc_now())
                updated += 1
            except Exception as exc:  # noqa: BLE001
                failed.append(slug)
                progress(f"Профиль {slug}: ошибка — {exc}")
            if (updated + len(failed)) % 15 == 0 or (updated + len(failed)) == len(selected):
                progress(f"Профили бойцов: {updated + len(failed)}/{len(selected)} (успешно {updated})")

    if failed and retry_failed:
        # Одна последовательная повторная попытка для «упавших» бойцов.
        still_failed: list[str] = []
        progress(f"Профили бойцов: повторяю {len(failed)} неудачных запросов…")
        for slug in failed:
            try:
                detail = ufc_source.fetch_athlete_detail(slug)
                with conn:
                    _save_detail(conn, detail, utc_now())
                updated += 1
            except Exception:  # noqa: BLE001
                still_failed.append(slug)
        failed = still_failed

    conn.commit()
    return {"updated": updated, "failed": failed, "selected": len(selected)}


def ranked_slugs(conn) -> list[str]:
    rows = conn.execute(
        "SELECT athlete_slug, MIN(position) AS pos FROM rankings GROUP BY athlete_slug ORDER BY pos"
    ).fetchall()
    return [row["athlete_slug"] for row in rows]


# ---------------------------------------------------------------------------
# События и карды
# ---------------------------------------------------------------------------

_EVENT_LISTING_UPSERT = """
INSERT INTO events(
    slug, headline, status, date_ts, date_text, venue, city, country, location,
    image_url, detail_url, listing_synced_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(slug) DO UPDATE SET
    headline = COALESCE(excluded.headline, events.headline),
    status = excluded.status,
    date_ts = COALESCE(excluded.date_ts, events.date_ts),
    date_text = COALESCE(excluded.date_text, events.date_text),
    venue = COALESCE(excluded.venue, events.venue),
    city = COALESCE(excluded.city, events.city),
    country = COALESCE(excluded.country, events.country),
    location = COALESCE(excluded.location, events.location),
    image_url = COALESCE(events.image_url, excluded.image_url),
    detail_url = excluded.detail_url,
    listing_synced_at = excluded.listing_synced_at,
    updated_at = excluded.updated_at
"""


def _infer_event_status(date_ts: int | None, fights: list[dict[str, Any]], existing_status: str | None = None) -> str:
    if date_ts:
        # Событие считаем завершённым, если официальное время старта прошло более 6 часов назад.
        if date_ts < int(datetime.now(timezone.utc).timestamp()) - 6 * 3600:
            return "past"
        return "upcoming"
    if any(f.get("method") or f.get("winner_corner") for f in fights):
        return "past"
    return existing_status or "upcoming"


def _save_event_detail(conn, detail: dict[str, Any], fights: list[dict[str, Any]], now: str, *, listing: dict[str, Any] | None = None) -> None:
    slug = detail["slug"]
    existing = conn.execute("SELECT * FROM events WHERE slug = ?", (slug,)).fetchone()

    source_listing = listing or {}
    name = detail.get("name") or (existing["name"] if existing else None) or source_listing.get("name")
    headline = (
        detail.get("headline")
        or (existing["headline"] if existing else None)
        or source_listing.get("headline")
    )
    date_ts = detail.get("date_ts") or (existing["date_ts"] if existing else None) or source_listing.get("date_ts")
    date_text = (
        (existing["date_text"] if existing else None)
        or source_listing.get("date_text")
        or detail.get("time_text")
    )
    time_text = detail.get("time_text") or (existing["time_text"] if existing else None)
    venue = (existing["venue"] if existing else None) or source_listing.get("venue") or detail.get("venue")
    city = (existing["city"] if existing else None) or source_listing.get("city")
    country = (existing["country"] if existing else None) or source_listing.get("country")
    location = (
        (existing["location"] if existing else None)
        or source_listing.get("location")
        or detail.get("location")
    )
    image_url = detail.get("image_url") or (existing["image_url"] if existing else None)
    status = _infer_event_status(date_ts, fights, existing["status"] if existing else None)
    detail_url = detail.get("detail_url") or (existing["detail_url"] if existing else None)

    conn.execute(
        """
        INSERT INTO events(
            slug, name, headline, status, date_ts, date_text, time_text, venue, city, country,
            location, image_url, detail_url, card_synced_at, listing_synced_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(slug) DO UPDATE SET
            name = COALESCE(excluded.name, events.name),
            headline = COALESCE(excluded.headline, events.headline),
            status = excluded.status,
            date_ts = COALESCE(excluded.date_ts, events.date_ts),
            date_text = COALESCE(excluded.date_text, events.date_text),
            time_text = COALESCE(excluded.time_text, events.time_text),
            venue = COALESCE(excluded.venue, events.venue),
            city = COALESCE(excluded.city, events.city),
            country = COALESCE(excluded.country, events.country),
            location = COALESCE(excluded.location, events.location),
            image_url = COALESCE(excluded.image_url, events.image_url),
            detail_url = COALESCE(excluded.detail_url, events.detail_url),
            card_synced_at = excluded.card_synced_at,
            listing_synced_at = COALESCE(excluded.listing_synced_at, events.listing_synced_at),
            updated_at = excluded.updated_at
        """,
        (
            slug,
            name,
            headline,
            status,
            date_ts,
            date_text,
            time_text,
            venue,
            city,
            country,
            location,
            image_url,
            detail_url,
            now,
            source_listing.get("_listing_now"),
            now,
        ),
    )

    conn.execute("DELETE FROM event_fights WHERE event_slug = ?", (slug,))
    for fight in fights:
        conn.execute(
            """
            INSERT INTO event_fights(
                event_slug, fmid, bout_order, segment, weight_class, bout_label, is_title,
                red_slug, red_name, red_rank, red_image, red_country, red_odds,
                blue_slug, blue_name, blue_rank, blue_image, blue_country, blue_odds,
                winner_corner, round, time, method, awards_json, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slug,
                fight.get("fmid"),
                fight.get("bout_order"),
                fight.get("segment"),
                fight.get("weight_class"),
                fight.get("bout_label"),
                fight.get("is_title", 0),
                fight.get("red_slug"),
                fight.get("red_name"),
                fight.get("red_rank"),
                fight.get("red_image"),
                fight.get("red_country"),
                fight.get("red_odds"),
                fight.get("blue_slug"),
                fight.get("blue_name"),
                fight.get("blue_rank"),
                fight.get("blue_image"),
                fight.get("blue_country"),
                fight.get("blue_odds"),
                fight.get("winner_corner"),
                fight.get("round"),
                fight.get("time"),
                fight.get("method"),
                json.dumps(fight.get("awards") or [], ensure_ascii=False),
                fight.get("status"),
            ),
        )


def refresh_event(slug: str, conn=None, *, progress: ProgressFn = _silent) -> dict[str, Any]:
    """Загружает кард события по требованию (например, из истории боёв)."""
    own_conn = conn is None
    if own_conn:
        init_db()
        conn = connect()
    lock = _slug_lock(f"event:{slug}")
    with lock:
        log_id = start_sync_log(conn, f"event:{slug}")
        try:
            progress(f"Событие {slug}: загружаю кард…")
            detail, fights = ufc_source.fetch_event_detail(slug)
            with conn:
                _save_event_detail(conn, detail, fights, utc_now())
            finish_sync_log(conn, log_id, "ok", f"fights={len(fights)}")
            return {"event": detail, "fights": fights}
        except Exception as exc:
            finish_sync_log(conn, log_id, "error", str(exc))
            raise
        finally:
            if own_conn:
                conn.close()


def sync_events(conn=None, *, workers: int = 4, progress: ProgressFn = _silent) -> dict[str, Any]:
    """Синхронизирует ближайшие и недавние события вместе с кардами."""
    own_conn = conn is None
    if own_conn:
        init_db()
        conn = connect()
    log_id = start_sync_log(conn, "events")
    try:
        progress("События: загружаю список ufc.com/events…")
        listing = ufc_source.fetch_events_listing()
        now = utc_now()
        with conn:
            for event in listing:
                conn.execute(
                    _EVENT_LISTING_UPSERT,
                    (
                        event["slug"],
                        event.get("headline"),
                        event.get("status") or "upcoming",
                        event.get("date_ts"),
                        event.get("date_text"),
                        event.get("venue"),
                        event.get("city"),
                        event.get("country"),
                        event.get("location"),
                        event.get("image_url"),
                        event.get("detail_url") or f"{ufc_source.BASE_URL}/event/{event['slug']}",
                        now,
                        now,
                    ),
                )
        progress(f"События: в списке {len(listing)}, загружаю карды…")

        details: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        failed: list[str] = []
        done = 0

        def load(slug: str):
            return slug, ufc_source.fetch_event_detail(slug)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(load, event["slug"]): event["slug"] for event in listing}
            for future in as_completed(futures):
                slug = futures[future]
                try:
                    _, payload = future.result()
                    details[slug] = payload
                except Exception as exc:  # noqa: BLE001
                    failed.append(slug)
                    progress(f"Событие {slug}: ошибка — {exc}")
                done += 1
                if done % 4 == 0 or done == len(listing):
                    progress(f"События: обработано {done}/{len(listing)}")

        listing_now = now
        with conn:
            for event in listing:
                slug = event["slug"]
                if slug in details:
                    detail, fights = details[slug]
                    _save_event_detail(
                        conn, detail, fights, utc_now(), listing={**event, "_listing_now": listing_now}
                    )
        set_meta(conn, "events_synced_at", utc_now())
        conn.commit()
        finish_sync_log(conn, log_id, "ok" if not failed else "partial", f"events={len(listing)}, failed={failed}")
        return {"events": len(listing), "cards": len(details), "failed": failed}
    except Exception as exc:
        finish_sync_log(conn, log_id, "error", str(exc))
        raise
    finally:
        if own_conn:
            conn.close()


# ---------------------------------------------------------------------------
# Сводные сценарии
# ---------------------------------------------------------------------------

def sync_all(
    *,
    mode: str = "full",
    workers: int = 5,
    progress: ProgressFn = print,
    refresh_ranked_details: bool | None = None,
) -> dict[str, Any]:
    """Полная или быстрая синхронизация.

    full  — рейтинги, события, весь каталог и подробные профили всех рейтинговых бойцов.
    quick — рейтинги, события и подробные профили рейтинговых бойцов, у которых истёк TTL.
    """
    init_db()
    conn = connect()
    started = utc_now()
    summary: dict[str, Any] = {"mode": mode}
    try:
        summary["rankings"] = sync_rankings(conn, progress=progress)
        summary["events"] = sync_events(conn, workers=max(2, workers - 1), progress=progress)

        if mode == "full":
            summary["roster"] = sync_roster(conn, workers=workers, progress=progress)
            slugs = ranked_slugs(conn)
            force_details = True if refresh_ranked_details is None else refresh_ranked_details
            summary["details"] = enrich_fighters(
                conn, slugs, workers=workers, force=force_details, progress=progress
            )
        elif mode == "quick":
            slugs = ranked_slugs(conn)
            summary["details"] = enrich_fighters(
                conn,
                slugs,
                workers=workers,
                ttl_hours=DETAIL_TTL_HOURS,
                force=bool(refresh_ranked_details),
                progress=progress,
            )
        else:
            raise ValueError(f"Неизвестный режим синхронизации: {mode}")

        finished = utc_now()
        set_meta(conn, "last_full_sync_at" if mode == "full" else "last_quick_sync_at", finished)
        set_meta(conn, "last_sync_started_at", started)
        set_meta(conn, "last_sync_finished_at", finished)
        conn.commit()
        summary["finished_at"] = finished
        progress("Синхронизация завершена.")
        return summary
    finally:
        conn.close()


def sync_due(progress: ProgressFn = print) -> dict[str, Any]:
    """Плановая проверка: обновляет только то, что устарело."""
    init_db()
    conn = connect()
    actions: dict[str, Any] = {}
    try:
        meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
        if is_stale(meta.get("rankings_synced_at"), RANKINGS_TTL_HOURS):
            actions["rankings"] = sync_rankings(conn, progress=progress)
        if is_stale(meta.get("events_synced_at"), EVENT_TTL_HOURS):
            actions["events"] = sync_events(conn, progress=progress)
        if is_stale(meta.get("roster_synced_at"), ROSTER_TTL_HOURS):
            actions["roster"] = sync_roster(conn, progress=progress)
            # После обновления каталога имеет смысл освежить и рейтинговых бойцов.
            actions["details"] = enrich_fighters(
                conn, ranked_slugs(conn), ttl_hours=DETAIL_TTL_HOURS, progress=progress
            )
        else:
            actions["details"] = enrich_fighters(
                conn, ranked_slugs(conn), ttl_hours=DETAIL_TTL_HOURS, progress=progress
            )
        if actions:
            set_meta(conn, "last_sync_finished_at", utc_now())
            conn.commit()
        return actions
    finally:
        conn.close()
