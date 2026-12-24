"""Чтение данных и подготовка моделей для страниц и API."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import sync_service, ufc_source
from .constants import (
    DIVISION_ORDER,
    METHODS_RU,
    MONTHS_GEN,
    MONTHS_SHORT,
    OUTCOME_RU,
    RANKING_GROUPS,
    WEEKDAYS_RU,
    build_search_key,
    division_info,
    division_ru,
    method_ru,
    normalize_text,
    ranking_group_info,
    transliterate_ru,
)
from .db import connect, get_all_meta, get_meta, utc_now

ET = ZoneInfo("America/New_York")
MSK = ZoneInfo("Europe/Moscow")

PER_PAGE = 24
DETAIL_TTL_HOURS = sync_service.DETAIL_TTL_HOURS
EVENT_TTL_HOURS = sync_service.EVENT_TTL_HOURS

SEGMENTS_RU = {
    "Main Card": "Основной кард",
    "Prelims": "Прелимы",
    "Early Prelims": "Ранние прелимы",
}
AWARDS_RU = {
    "Performance of the Night": "Выступление вечера",
    "Fight of the Night": "Бой вечера",
    "Knockout of the Night": "Нокаут вечера",
    "Submission of the Night": "Сабмишен вечера",
}
POSITION_RU = {"Standing": "В стойке", "Clinch": "В клинче", "Ground": "В партере"}
TARGET_RU = {"Head": "В голову", "Body": "В корпус", "Legs": "По ногам"}
METHOD_SHORT_RU = {"KO/TKO": "Нокаут / TKO", "DEC": "Решением", "SUB": "Сабмишен"}

_attempt_guard = threading.Lock()
_attempts: dict[str, float] = {}
_ATTEMPT_COOLDOWN = 300  # секунд между повторными попытками при ошибке


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------

def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def format_sync_time(value: str | None, *, short: bool = False) -> str:
    parsed = parse_iso(value)
    if not parsed:
        return "—"
    if short:
        return parsed.strftime("%d.%m.%Y")
    return parsed.strftime("%d.%m.%Y, %H:%M UTC")


def event_date_view(date_ts: int | None) -> dict[str, Any]:
    if not date_ts:
        return {
            "has_date": False,
            "ts": None,
            "long": "Дата уточняется",
            "short": "Скоро",
            "day": "--",
            "month_short": "—",
            "weekday": "",
            "year": "",
            "time_et": "",
            "time_et_short": "",
            "time_msk": "",
            "msk_next_day": False,
        }
    dt_et = datetime.fromtimestamp(int(date_ts), tz=ET)
    dt_msk = datetime.fromtimestamp(int(date_ts), tz=MSK)
    tz_abbr = dt_et.tzname() or "ET"
    return {
        "has_date": True,
        "ts": int(date_ts),
        "long": f"{dt_et.day} {MONTHS_GEN[dt_et.month - 1]} {dt_et.year}",
        "short": f"{dt_et.day} {MONTHS_SHORT[dt_et.month - 1]}",
        "day": f"{dt_et.day:02d}",
        "month_short": MONTHS_SHORT[dt_et.month - 1].upper(),
        "weekday": WEEKDAYS_RU[dt_et.weekday()],
        "year": str(dt_et.year),
        "time_et": f"{dt_et.strftime('%H:%M')} {tz_abbr}",
        "time_et_short": f"{dt_et.strftime('%H:%M')} {tz_abbr}",
        "time_msk": f"{dt_msk.strftime('%H:%M')} МСК",
        "msk_next_day": dt_msk.date() > dt_et.date(),
        "msk_date": f"{dt_msk.day} {MONTHS_GEN[dt_msk.month - 1]}",
    }


def fight_date_view(iso_date: str | None, fallback: str | None = None) -> dict[str, str]:
    if iso_date:
        try:
            parsed = date.fromisoformat(iso_date)
            return {
                "iso": iso_date,
                "display": parsed.strftime("%d.%m.%Y"),
                "year": str(parsed.year),
            }
        except ValueError:
            pass
    return {"iso": "", "display": fallback or "Дата неизвестна", "year": ""}


def initials(name: str) -> str:
    parts = [part for part in re.split(r"\s+", (name or "").strip()) if part]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _fmt_number(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def format_height_cm(inches: float | None) -> str | None:
    if inches is None:
        return None
    return f"{round(float(inches) * 2.54)} см"


def format_weight(raw: str | None) -> str | None:
    if not raw:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*lbs?", raw, re.I)
    if match:
        kg = round(float(match.group(1)) * 0.45359237)
        return f"{raw} ({kg} кг)"
    return raw


def title_case_slug(slug: str | None) -> str:
    if not slug:
        return "Неизвестно"
    return " ".join(part.capitalize() for part in slug.replace("_", "-").split("-") if part)


# ---------------------------------------------------------------------------
# Рейтинговый индекс и карточки бойцов
# ---------------------------------------------------------------------------

def build_rank_index(conn) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    rows = conn.execute("SELECT * FROM rankings ORDER BY position").fetchall()
    for row in rows:
        slug = row["athlete_slug"]
        entry = index.setdefault(
            slug,
            {
                "champions": [],
                "division_ranks": [],
                "p4p_men": None,
                "p4p_women": None,
                "is_ranked": False,
                "best_position": 10**9,
            },
        )
        meta = ranking_group_info(row["group_name"])
        entry["best_position"] = min(entry["best_position"], int(row["position"] or 10**9))
        if row["rank"] == 0:
            entry["champions"].append(
                {
                    "division": meta.get("weight_class"),
                    "division_ru": division_ru(meta.get("weight_class")),
                    "division_short": division_ru(meta.get("weight_class"), short=True),
                    "group_slug": row["group_slug"],
                }
            )
            continue
        entry["is_ranked"] = True
        if row["group_slug"] == "p4p-men":
            entry["p4p_men"] = int(row["rank"])
        elif row["group_slug"] == "p4p-women":
            entry["p4p_women"] = int(row["rank"])
        else:
            entry["division_ranks"].append(
                {
                    "rank": int(row["rank"]),
                    "division": meta.get("weight_class"),
                    "division_ru": division_ru(meta.get("weight_class")),
                    "division_short": division_ru(meta.get("weight_class"), short=True),
                    "group_slug": row["group_slug"],
                    "group_name": row["group_name"],
                }
            )
    return index


def _badges_for(entry: dict[str, Any] | None) -> list[dict[str, str]]:
    if not entry:
        return []
    badges: list[dict[str, str]] = []
    for champ in entry.get("champions", []):
        badges.append(
            {
                "kind": "champion",
                "label": f"Чемпион · {champ['division_short']}",
                "short": "Чемпион",
                "title": f"Действующий чемпион UFC: {champ['division_ru']}",
            }
        )
    if entry.get("p4p_men"):
        badges.append(
            {
                "kind": "p4p",
                "label": f"№{entry['p4p_men']} P4P",
                "short": f"№{entry['p4p_men']} P4P",
                "title": f"№{entry['p4p_men']} в мужском рейтинге pound-for-pound",
            }
        )
    if entry.get("p4p_women"):
        badges.append(
            {
                "kind": "p4p",
                "label": f"№{entry['p4p_women']} P4P",
                "short": f"№{entry['p4p_women']} P4P",
                "title": f"№{entry['p4p_women']} в женском рейтинге pound-for-pound",
            }
        )
    for rank in entry.get("division_ranks", []):
        badges.append(
            {
                "kind": "rank",
                "label": f"№{rank['rank']} · {rank['division_short']}",
                "short": f"№{rank['rank']}",
                "title": f"№{rank['rank']} в дивизионе «{rank['division_ru']}»",
            }
        )
    return badges


def athlete_view(row, rank_index: dict[str, dict[str, Any]]) -> dict[str, Any]:
    data = dict(row)
    slug = data["slug"]
    entry = rank_index.get(slug)
    badges = _badges_for(entry)
    wins = data.get("wins") or 0
    losses = data.get("losses") or 0
    draws = data.get("draws") or 0
    total = wins + losses + draws
    division = data.get("division")
    info = division_info(division)
    d = {
        **data,
        "url": f"/fighters/{slug}",
        "source_url": data.get("profile_url") or f"{ufc_source.BASE_URL}/athlete/{slug}",
        "photo": data.get("image_url") or data.get("hero_image_url"),
        "hero_photo": data.get("hero_image_url") or data.get("image_url"),
        "initials": initials(data.get("name") or ""),
        "division_ru": info["ru"],
        "division_short": info["short"],
        "division_slug": info.get("slug", ""),
        "record_display": f"{wins}-{losses}-{draws}",
        "record_line": data.get("record_raw") or f"{wins}-{losses}-{draws}",
        "has_record": total > 0,
        "win_pct": round(wins / total * 100) if total else 0,
        "badges": badges,
        "primary_badge": badges[0] if badges else None,
        "rank_entry": entry,
        "best_position": (entry or {}).get("best_position", 10**9),
        "is_ranked": bool((entry or {}).get("is_ranked") or (entry or {}).get("champions")),
        "is_champion": bool((entry or {}).get("champions")),
        "is_detailed": bool(data.get("detail_synced_at")),
        "nickname": data.get("nickname") or None,
        "status": data.get("status") or None,
    }
    stats = {}
    if data.get("stats_json"):
        try:
            stats = json.loads(data["stats_json"])
        except (ValueError, TypeError):
            stats = {}
    d["stats"] = stats
    try:
        d["tags"] = json.loads(data.get("tags_json") or "[]")
    except (ValueError, TypeError):
        d["tags"] = []
    return d


def load_athlete_views(conn) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    rank_index = build_rank_index(conn)
    rows = conn.execute("SELECT * FROM athletes").fetchall()
    views = {row["slug"]: athlete_view(row, rank_index) for row in rows}
    return views, rank_index


# ---------------------------------------------------------------------------
# Поиск и каталог бойцов
# ---------------------------------------------------------------------------

def _query_variants(query: str) -> list[list[str]]:
    query = (query or "").strip()
    if not query:
        return []
    variants: list[list[str]] = []

    def add(value: str) -> None:
        tokens = normalize_text(value).split()
        if tokens and tokens not in variants:
            variants.append(tokens)

    add(query)
    add(transliterate_ru(query))
    return variants


def _matches_query(search_key: str, variants: list[list[str]]) -> bool:
    if not variants:
        return True
    for tokens in variants:
        if all(token in search_key for token in tokens):
            return True
    return False


def _search_score(view: dict[str, Any], variants: list[list[str]]) -> float:
    search_key = view.get("search_key") or ""
    name_key = normalize_text(view.get("name") or "")
    score = 10.0
    for tokens in variants:
        phrase = " ".join(tokens)
        if name_key == phrase:
            score = min(score, -10.0)
        elif any(name_key.startswith(token) for token in tokens):
            score = min(score, -6.0)
        elif phrase in name_key:
            score = min(score, -4.0)
        elif search_key.startswith(phrase):
            score = min(score, -2.0)
        elif search_key.find(phrase) >= 0:
            score = min(score, 0.0)
    if view.get("is_champion"):
        score -= 0.8
    elif view.get("is_ranked"):
        score -= 0.4
    return score


def search_fighters(views: dict[str, dict[str, Any]], query: str, limit: int = 8) -> list[dict[str, Any]]:
    variants = _query_variants(query)
    if not variants:
        return []
    found = [
        (view, _search_score(view, variants))
        for view in views.values()
        if _matches_query(view.get("search_key") or "", variants)
    ]
    found.sort(key=lambda pair: (pair[1], pair[0]["best_position"], (pair[0]["name"] or "").lower()))
    return [view for view, _ in found[:limit]]


def fighter_search_payload(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": view["slug"],
        "name": view["name"],
        "nickname": view.get("nickname"),
        "division": view["division_ru"],
        "record": view["record_display"],
        "photo": view.get("photo"),
        "url": view["url"],
        "badge": view["primary_badge"]["label"] if view.get("primary_badge") else None,
        "badge_kind": view["primary_badge"]["kind"] if view.get("primary_badge") else None,
    }


def _division_sort_key(division: str | None) -> tuple[int, str]:
    if not division:
        return (len(DIVISION_ORDER) + 1, "")
    if division in DIVISION_ORDER:
        return (DIVISION_ORDER.index(division), division)
    if division == "Catch Weight" or division == "Catchweight":
        return (len(DIVISION_ORDER), division)
    return (len(DIVISION_ORDER) + 2, division)


def query_fighters(conn, args) -> dict[str, Any]:
    views, _ = load_athlete_views(conn)

    q = (args.get("q") or "").strip()[:80]
    division = (args.get("division") or "").strip()
    status = (args.get("status") or "all").strip()
    sort = (args.get("sort") or "rank").strip()
    if sort not in ("rank", "name", "wins"):
        sort = "rank"
    if status not in ("all", "champions", "ranked", "unranked"):
        status = "all"
    try:
        page = int(args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1

    # Справочник дивизионов для фильтра.
    counts: dict[str, int] = {}
    for view in views.values():
        raw = view.get("division")
        if raw:
            counts[raw] = counts.get(raw, 0) + 1
    division_options = [
        {"value": name, "label": division_ru(name), "count": counts[name]}
        for name in sorted(counts, key=_division_sort_key)
    ]
    if division not in counts:
        division = ""

    variants = _query_variants(q)
    selected: list[dict[str, Any]] = []
    for view in views.values():
        if division and view.get("division") != division:
            continue
        if status == "champions" and not view["is_champion"]:
            continue
        if status == "ranked" and not view["is_ranked"]:
            continue
        if status == "unranked" and view["is_ranked"]:
            continue
        if variants and not _matches_query(view.get("search_key") or "", variants):
            continue
        selected.append(view)

    if sort == "name":
        selected.sort(key=lambda v: ((v.get("name") or "").lower(), v["slug"]))
    elif sort == "wins":
        selected.sort(
            key=lambda v: (
                -(v.get("wins") or 0),
                v.get("losses") or 0,
                -v.get("draws") or 0,
                (v.get("name") or "").lower(),
            )
        )
    else:
        selected.sort(
            key=lambda v: (
                0 if v["is_champion"] else (1 if v["is_ranked"] else 2),
                v["best_position"],
                (v.get("name") or "").lower(),
            )
        )

    total = len(selected)
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(1, page), pages)
    start = (page - 1) * PER_PAGE
    items = selected[start : start + PER_PAGE]

    base_params = {"q": q, "division": division, "status": status, "sort": sort}

    def page_url(number: int) -> str:
        params = {key: value for key, value in base_params.items() if value}
        if number > 1:
            params["page"] = str(number)
        return "/fighters" + ("?" + urlencode(params) if params else "")

    # Окно пагинации.
    window = sorted(set([1, pages] + list(range(max(1, page - 2), min(pages, page + 2) + 1))))
    pagination: list[dict[str, Any]] = []
    prev = 0
    for number in window:
        if prev and number - prev > 1:
            pagination.append({"ellipsis": True})
        pagination.append({"number": number, "current": number == page, "url": page_url(number)})
        prev = number

    active_filters = bool(q or division or status != "all" or sort != "rank")
    return {
        "items": items,
        "total": total,
        "page": page,
        "pages": pages,
        "per_page": PER_PAGE,
        "q": q,
        "division": division,
        "status": status,
        "sort": sort,
        "division_options": division_options,
        "active_filters": active_filters,
        "pagination": pagination,
        "prev_url": page_url(page - 1) if page > 1 else None,
        "next_url": page_url(page + 1) if page < pages else None,
        "reset_url": "/fighters",
        "range_start": start + 1 if total else 0,
        "range_end": min(start + PER_PAGE, total),
    }


# ---------------------------------------------------------------------------
# Рейтинги
# ---------------------------------------------------------------------------

def get_rankings_view(conn) -> dict[str, Any]:
    views, _ = load_athlete_views(conn)
    rows = conn.execute("SELECT * FROM rankings ORDER BY position").fetchall()
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        slug = row["group_slug"]
        if slug not in groups:
            meta = ranking_group_info(row["group_name"])
            groups[slug] = {
                "slug": slug,
                "name": row["group_name"],
                "ru": meta["ru"],
                "short": meta["short"],
                "category": meta["category"],
                "gender": meta["gender"],
                "weight_class": meta["weight_class"],
                "champion": None,
                "rows": [],
            }
            order.append(slug)
        group = groups[slug]
        view = views.get(row["athlete_slug"])
        item = {
            "rank": int(row["rank"]),
            "slug": row["athlete_slug"],
            "name": row["athlete_name"] or (view["name"] if view else title_case_slug(row["athlete_slug"])),
            "url": f"/fighters/{row['athlete_slug']}",
            "photo": (view.get("photo") if view else None) or row["athlete_image"],
            "record": view["record_display"] if view else None,
            "division_ru": view["division_ru"] if view else None,
            "view": view,
            "change_label": row["change_label"],
            "change_delta": row["change_delta"],
            "change_raw": row["change_raw"],
        }
        if row["rank"] == 0:
            if row["athlete_image"]:
                item["photo"] = row["athlete_image"]
            group["champion"] = item
        else:
            group["rows"].append(item)

    ordered = [groups[slug] for slug in order]
    p4p = [g for g in ordered if g["category"] == "p4p"]
    divisions = [g for g in ordered if g["category"] == "division"]
    men_divisions = [g for g in divisions if g["gender"] == "men"]
    women_divisions = [g for g in divisions if g["gender"] == "women"]
    return {
        "p4p": p4p,
        "men_divisions": men_divisions,
        "women_divisions": women_divisions,
        "all": ordered,
        "synced_at": get_meta(conn, "rankings_synced_at"),
        "synced_label": format_sync_time(get_meta(conn, "rankings_synced_at")),
    }


# ---------------------------------------------------------------------------
# События
# ---------------------------------------------------------------------------

def event_view_from_row(row) -> dict[str, Any]:
    data = dict(row)
    slug = data["slug"]
    date_info = event_date_view(data.get("date_ts"))
    status = data.get("status") or "upcoming"
    return {
        **data,
        "name": data.get("name") or ufc_source.event_name_from_slug(slug) or "Событие UFC",
        "headline": data.get("headline") or "Кард уточняется",
        "url": f"/events/{slug}",
        "status": status,
        "is_upcoming": status == "upcoming",
        "status_ru": "Предстоящее событие" if status == "upcoming" else "Завершено",
        "status_short": "Скоро" if status == "upcoming" else "Завершено",
        "source_url": data.get("detail_url") or f"{ufc_source.BASE_URL}/event/{slug}",
        "date": date_info,
        "location_line": data.get("location") or data.get("venue") or "Место уточняется",
        "venue_short": data.get("venue") or data.get("location") or "",
    }


def get_events_view(conn) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM events ORDER BY COALESCE(date_ts, 0) DESC").fetchall()
    events = [event_view_from_row(row) for row in rows]
    upcoming = sorted(
        [e for e in events if e["is_upcoming"]],
        key=lambda e: (e.get("date_ts") is None, e.get("date_ts") or 0),
    )
    past = sorted(
        [e for e in events if not e["is_upcoming"]],
        key=lambda e: e.get("date_ts") or 0,
        reverse=True,
    )
    return {
        "upcoming": upcoming,
        "past": past,
        "featured": upcoming[0] if upcoming else (past[0] if past else None),
        "rest_upcoming": upcoming[1:4],
        "synced_at": get_meta(conn, "events_synced_at"),
        "synced_label": format_sync_time(get_meta(conn, "events_synced_at")),
    }


def _fight_corner_view(fight: dict[str, Any], color: str, event_is_upcoming: bool) -> dict[str, Any]:
    prefix = "red" if color == "red" else "blue"
    other = "blue" if color == "red" else "red"
    slug = fight.get(f"{prefix}_slug")
    name = fight.get(f"{prefix}_name") or title_case_slug(slug)
    winner = fight.get("winner_corner")
    outcome = None
    if winner in ("red", "blue"):
        outcome = "win" if winner == color else "loss"
    elif winner == "draw":
        outcome = "draw"
    elif winner == "nc":
        outcome = "nc"
    rank = fight.get(f"{prefix}_rank")
    rank_display = None
    if rank:
        rank_display = "Чемпион" if str(rank).strip().upper() == "C" else f"№{str(rank).lstrip('#')}"
    return {
        "color": color,
        "slug": slug,
        "name": name,
        "url": f"/fighters/{slug}" if slug else None,
        "image": fight.get(f"{prefix}_image"),
        "rank": rank,
        "rank_display": rank_display,
        "country": fight.get(f"{prefix}_country"),
        "odds": fight.get(f"{prefix}_odds"),
        "outcome": outcome,
        "outcome_label": OUTCOME_RU.get(outcome or "", ""),
        "is_winner": outcome == "win",
        "initials": initials(name),
    }


def _fight_view(fight: dict[str, Any], event_status: str) -> dict[str, Any]:
    event_is_upcoming = event_status == "upcoming"
    data = dict(fight)
    try:
        awards_raw = json.loads(data.get("awards_json") or "[]")
    except (ValueError, TypeError):
        awards_raw = []
    red = _fight_corner_view(data, "red", event_is_upcoming)
    blue = _fight_corner_view(data, "blue", event_is_upcoming)
    has_result = bool(data.get("winner_corner") or data.get("method"))
    method_raw = data.get("method")
    label = data.get("bout_label") or ""
    is_interim = "interim" in label.lower()
    weight_display = division_ru(data.get("weight_class")) if data.get("weight_class") else "Весовая категория"
    return {
        **data,
        "red": red,
        "blue": blue,
        "has_result": has_result,
        "is_upcoming": event_is_upcoming and not has_result,
        "method_raw": method_raw,
        "method_ru": method_ru(method_raw),
        "round": data.get("round"),
        "time": data.get("time"),
        "weight_display": weight_display,
        "is_title": bool(data.get("is_title")),
        "is_interim": is_interim,
        "awards": [{"raw": a, "ru": AWARDS_RU.get(a, a)} for a in awards_raw],
        "segment_ru": SEGMENTS_RU.get(data.get("segment") or "", data.get("segment") or "Кард"),
    }


def _group_fights(fights: list[dict[str, Any]], event_status: str) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for fight in fights:
        segment = fight.get("segment") or "Main Card"
        groups.setdefault(segment, []).append(_fight_view(fight, event_status))
    ordered_names = [name for name in ("Main Card", "Prelims", "Early Prelims") if name in groups]
    ordered_names += [name for name in groups if name not in ordered_names]
    return [
        {"key": name, "title": SEGMENTS_RU.get(name, name), "fights": groups[name]}
        for name in ordered_names
    ]


def get_event_detail_view(conn, slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM events WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        return None
    event = event_view_from_row(row)
    fights = [dict(r) for r in conn.execute(
        "SELECT * FROM event_fights WHERE event_slug = ? ORDER BY bout_order, id", (slug,)
    ).fetchall()]
    event["fight_groups"] = _group_fights(fights, event["status"])
    event["fights_count"] = len(fights)
    event["title_fights"] = sum(1 for f in fights if f.get("is_title"))
    event["card_synced_label"] = format_sync_time(row["card_synced_at"])
    # Количество боёв в каждом сегменте для навигации.
    event["segments"] = [
        {"key": group["key"], "title": group["title"], "count": len(group["fights"])}
        for group in event["fight_groups"]
    ]
    return event


# ---------------------------------------------------------------------------
# Страница бойца
# ---------------------------------------------------------------------------

def _format_bio(athlete: dict[str, Any]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []

    def add(label: str, value: str | None, icon: str = "") -> None:
        if value:
            items.append({"label": label, "value": value, "icon": icon})

    if athlete.get("age") is not None:
        add("Возраст", f"{athlete['age']} лет" if athlete["age"] % 10 not in (1, 2, 3, 4) or 10 <= athlete["age"] % 100 <= 20 else f"{athlete['age']} года")
    add("Рост", format_height_cm(athlete.get("height_in")))
    add("Вес", format_weight(athlete.get("weight_raw")))
    add("Размах рук", format_height_cm(athlete.get("reach_in")))
    add("Размах ног", format_height_cm(athlete.get("leg_reach_in")))
    add("Место рождения", athlete.get("place_of_birth"))
    add("Тренируется в", athlete.get("trains_at"))
    add("Стиль", athlete.get("fighting_style"))
    add("Дебют в UFC", athlete.get("octagon_debut"))
    return items


def _build_stats_view(athlete: dict[str, Any]) -> dict[str, Any]:
    stats = athlete.get("stats") or {}
    rings: list[dict[str, Any]] = []
    sa = stats.get("striking_accuracy")
    if sa and sa.get("attempted"):
        rings.append(
            {
                "key": "striking",
                "title": "Точность значимых ударов",
                "landed": sa.get("landed"),
                "attempted": sa.get("attempted"),
                "pct": sa.get("pct") if sa.get("pct") is not None else round((sa.get("landed") or 0) / sa["attempted"] * 100),
                "value": f"{sa.get('landed', '—')} / {sa.get('attempted', '—')}",
                "caption": "нанесено / попыток",
                "note": "Значимые удары — это удары на дистанции, а также акцентированные удары в клинче и партере.",
            }
        )
    ta = stats.get("takedown_accuracy")
    if ta and ta.get("attempted"):
        rings.append(
            {
                "key": "takedown",
                "title": "Точность тейкдаунов",
                "landed": ta.get("landed"),
                "attempted": ta.get("attempted"),
                "pct": ta.get("pct") if ta.get("pct") is not None else round((ta.get("landed") or 0) / ta["attempted"] * 100),
                "value": f"{ta.get('landed', '—')} / {ta.get('attempted', '—')}",
                "caption": "переводов / попыток",
                "note": "Тейкдаун засчитывается, когда боец переводит соперника в партер и контролирует его достаточное время.",
            }
        )

    metric_defs = [
        ("sig_str_landed_per_min", "Знач. ударов наносит", "за минуту"),
        ("sig_str_absorbed_per_min", "Знач. ударов пропускает", "за минуту"),
        ("sig_str_defense_pct", "Защита от знач. ударов", "%"),
        ("takedown_avg", "Тейкдаунов", "за 15 минут"),
        ("takedown_defense_pct", "Защита от тейкдаунов", "%"),
        ("submission_avg", "Сабмишенов", "за 15 минут"),
        ("knockdown_avg", "Нокдаунов", "за 15 минут"),
        ("avg_fight_time", "Среднее время боя", ""),
    ]
    metrics: list[dict[str, Any]] = []
    for key, label, suffix in metric_defs:
        value = stats.get(key)
        if value is None or value == "":
            continue
        metrics.append(
            {
                "key": key,
                "label": label,
                "value": value if key == "avg_fight_time" else _fmt_number(value),
                "suffix": suffix,
            }
        )

    def bar_items(raw_items, translate) -> list[dict[str, Any]]:
        result = []
        for item in raw_items or []:
            pct = item.get("pct")
            if pct is None:
                pct = 0
            result.append(
                {
                    "label": translate.get(item.get("label"), item.get("label") or "—"),
                    "value": _fmt_number(item.get("value")),
                    "pct": int(pct),
                }
            )
        return result

    positions = bar_items(stats.get("position"), POSITION_RU)
    targets = bar_items(stats.get("target"), TARGET_RU)
    methods = bar_items(stats.get("methods"), METHOD_SHORT_RU)

    # Если в блоке «Win by Method» пришли только проценты без количества — считаем по рекорду.
    if not methods and athlete.get("ko_wins") is not None:
        ko = athlete.get("ko_wins") or 0
        sub = athlete.get("sub_wins") or 0
        dec = max((athlete.get("wins") or 0) - ko - sub, 0)
        total_wins = max((athlete.get("wins") or 0), 1)
        for label, value in (("Нокаут / TKO", ko), ("Решением", dec), ("Сабмишен", sub)):
            if value:
                methods.append(
                    {"label": label, "value": str(value), "pct": round(value / total_wins * 100)}
                )

    return {
        "has_any": bool(rings or metrics or positions or targets or methods),
        "rings": rings,
        "metrics": metrics,
        "positions": positions,
        "targets": targets,
        "methods": methods,
    }


def _fight_history_view(conn, athlete_slug: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM fighter_fights WHERE athlete_slug = ? ORDER BY fight_order, id", (athlete_slug,)
    ).fetchall()
    events = {r["slug"]: r["name"] for r in conn.execute("SELECT slug, name FROM events").fetchall()}
    fights: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        event_slug = data.get("event_slug")
        event_name = events.get(event_slug) or data.get("event_name") or ufc_source.event_name_from_slug(event_slug) or "UFC"
        outcome = data.get("outcome")
        fight_id = data.get("fight_id")
        internal_url = f"/events/{event_slug}" if event_slug else None
        fights.append(
            {
                **data,
                "opponent_name": data.get("opponent_name") or title_case_slug(data.get("opponent_slug")),
                "opponent_url": f"/fighters/{data['opponent_slug']}" if data.get("opponent_slug") else None,
                "opponent_initials": initials(data.get("opponent_name") or ""),
                "outcome": outcome,
                "outcome_label": OUTCOME_RU.get(outcome or "", "Нет данных"),
                "outcome_known": outcome in OUTCOME_RU,
                "method_ru": method_ru(data.get("method")),
                "method_raw": data.get("method"),
                "date": fight_date_view(data.get("fight_date"), data.get("date_text")),
                "event_display": event_name,
                "event_internal_url": internal_url,
                "source_url": data.get("event_url") or (f"{ufc_source.BASE_URL}/event/{event_slug}" + (f"#{fight_id}" if fight_id else "") if event_slug else None),
            }
        )
    return fights


def get_fighter_detail_view(conn, slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM athletes WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        return None
    rank_index = build_rank_index(conn)
    athlete = athlete_view(row, rank_index)
    athlete["bio_items"] = _format_bio(athlete)
    athlete["stats_view"] = _build_stats_view(athlete)
    athlete["fights"] = _fight_history_view(conn, slug)
    athlete["fights_count"] = len(athlete["fights"])
    athlete["detail_synced_label"] = format_sync_time(row["detail_synced_at"])
    athlete["has_details"] = bool(row["detail_synced_at"])

    # Сводка результатов по методам для шапки.
    summary: list[dict[str, Any]] = []
    if row["win_streak"] is not None:
        summary.append({"value": row["win_streak"], "label": "серия побед"})
    if row["ko_wins"] is not None:
        summary.append({"value": row["ko_wins"], "label": "побед нокаутом"})
    if row["sub_wins"] is not None:
        summary.append({"value": row["sub_wins"], "label": "побед сабмишеном"})
    if row["first_round_finishes"] is not None:
        summary.append({"value": row["first_round_finishes"], "label": "финишей в 1-м раунде"})
    athlete["hero_summary"] = summary

    # Верхние табы / сводка последних 5 боёв.
    last5 = [f for f in athlete["fights"] if f["outcome_known"]][:5]
    athlete["last5"] = last5
    athlete["next_fight"] = _next_event_for_athlete(conn, slug)
    return athlete


def _next_event_for_athlete(conn, slug: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT e.*, f.segment, f.bout_label, f.red_slug, f.red_name, f.blue_slug, f.blue_name, f.is_title
        FROM event_fights f JOIN events e ON e.slug = f.event_slug
        WHERE e.status = 'upcoming' AND (f.red_slug = ? OR f.blue_slug = ?)
        ORDER BY COALESCE(e.date_ts, 0) ASC LIMIT 1
        """,
        (slug, slug),
    ).fetchone()
    if row is None:
        return None
    event = event_view_from_row(row)
    is_red = row["red_slug"] == slug
    opponent_slug = row["blue_slug"] if is_red else row["red_slug"]
    opponent_name = row["blue_name"] if is_red else row["red_name"]
    opponent = conn.execute(
        "SELECT name, image_url, hero_image_url FROM athletes WHERE slug = ?", (opponent_slug,)
    ).fetchone() if opponent_slug else None
    return {
        **event,
        "opponent_slug": opponent_slug,
        "opponent_name": opponent["name"] if opponent and opponent["name"] else opponent_name,
        "opponent_photo": (opponent["image_url"] if opponent else None),
        "bout_label": row["bout_label"],
        "is_title": bool(row["is_title"]),
    }


def _ensure_attempt_allowed(key: str) -> bool:
    now = time.time()
    with _attempt_guard:
        last = _attempts.get(key, 0.0)
        if now - last < _ATTEMPT_COOLDOWN:
            return False
        _attempts[key] = now
        # Периодически чистим старые записи.
        if len(_attempts) > 500:
            for old_key in [k for k, v in _attempts.items() if now - v > 3600]:
                _attempts.pop(old_key, None)
        return True


def ensure_fighter_fresh(conn, slug: str) -> str | None:
    """Обновляет профиль, если данных нет или они устарели. Возвращает текст ошибки или None."""
    row = conn.execute("SELECT detail_synced_at FROM athletes WHERE slug = ?", (slug,)).fetchone()
    if row is not None and row["detail_synced_at"] and not sync_service.is_stale(row["detail_synced_at"], DETAIL_TTL_HOURS):
        return None
    if not _ensure_attempt_allowed(f"fighter:{slug}"):
        return None
    try:
        sync_service.refresh_fighter(slug, conn)
        return None
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def ensure_event_fresh(conn, slug: str) -> str | None:
    row = conn.execute("SELECT card_synced_at FROM events WHERE slug = ?", (slug,)).fetchone()
    if row is not None and row["card_synced_at"] and not sync_service.is_stale(row["card_synced_at"], EVENT_TTL_HOURS):
        return None
    if not _ensure_attempt_allowed(f"event:{slug}"):
        return None
    try:
        sync_service.refresh_event(slug, conn)
        return None
    except Exception as exc:  # noqa: BLE001
        return str(exc)


# ---------------------------------------------------------------------------
# Главная страница и общие метаданные
# ---------------------------------------------------------------------------

def get_common_meta(conn) -> dict[str, Any]:
    meta = get_all_meta(conn)
    stamps = [
        meta.get("rankings_synced_at"),
        meta.get("events_synced_at"),
        meta.get("roster_synced_at"),
    ]
    latest = max((s for s in stamps if s), default=None)
    return {
        "roster_synced_at": meta.get("roster_synced_at"),
        "rankings_synced_at": meta.get("rankings_synced_at"),
        "events_synced_at": meta.get("events_synced_at"),
        "last_full_sync_at": meta.get("last_full_sync_at"),
        "last_quick_sync_at": meta.get("last_quick_sync_at"),
        "last_sync_finished_at": meta.get("last_sync_finished_at"),
        "data_updated_at": latest,
        "data_updated_label": format_sync_time(latest, short=True),
        "data_updated_full": format_sync_time(latest),
    }


def get_home_view(conn) -> dict[str, Any]:
    views, rank_index = load_athlete_views(conn)

    rank_rows = conn.execute("SELECT * FROM rankings ORDER BY position").fetchall()
    champions: list[dict[str, Any]] = []
    p4p_men: list[dict[str, Any]] = []
    p4p_women: list[dict[str, Any]] = []
    for row in rank_rows:
        view = views.get(row["athlete_slug"])
        if view is None:
            continue
        if row["is_champion"] and len(view["badges"]) >= 1:
            item = dict(view)
            item["rank_division"] = division_ru(row["weight_class"])
            item["rank_division_short"] = division_ru(row["weight_class"], short=True)
            champions.append(item)
        if row["group_slug"] == "p4p-men" and row["rank"] and len(p4p_men) < 10:
            p4p_men.append(view)
        if row["group_slug"] == "p4p-women" and row["rank"] and len(p4p_women) < 5:
            p4p_women.append(view)

    upcoming_rows = conn.execute(
        "SELECT * FROM events WHERE status = 'upcoming' ORDER BY (date_ts IS NULL), date_ts ASC LIMIT 3"
    ).fetchall()
    past_rows = conn.execute(
        "SELECT * FROM events WHERE status = 'past' ORDER BY date_ts DESC LIMIT 3"
    ).fetchall()
    upcoming = [event_view_from_row(r) for r in upcoming_rows]
    past = [event_view_from_row(r) for r in past_rows]

    total_athletes = len(views)
    ranked_count = len({r["athlete_slug"] for r in rank_rows})
    event_count = conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
    bout_count = conn.execute("SELECT COUNT(*) AS c FROM event_fights").fetchone()["c"]
    detailed_count = sum(1 for v in views.values() if v["is_detailed"])
    fight_count = conn.execute("SELECT COUNT(*) AS c FROM fighter_fights").fetchone()["c"]
    hero_fighter = p4p_men[0] if p4p_men else (champions[0] if champions else None)

    meta = get_common_meta(conn)
    return {
        "hero_fighter": hero_fighter,
        "champions": champions,
        "p4p_men": p4p_men,
        "p4p_women": p4p_women,
        "upcoming": upcoming,
        "past": past,
        "featured_event": upcoming[0] if upcoming else (past[0] if past else None),
        "stats": {
            "athletes": total_athletes,
            "ranked": ranked_count,
            "events": event_count,
            "bouts": bout_count,
            "detailed": detailed_count,
            "fights": fight_count,
        },
        "meta": meta,
    }
