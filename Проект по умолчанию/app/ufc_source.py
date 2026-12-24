"""Клиент и парсеры официального сайта UFC.com.

Модуль не хранит состояние: функции получают HTML и возвращают
нормализованные словари, а сетевые обёртки умеют повторять запросы.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter

BASE_URL = "https://www.ufc.com"
ATHLETES_URL = f"{BASE_URL}/athletes/all"
RANKINGS_URL = f"{BASE_URL}/rankings"
EVENTS_URL = f"{BASE_URL}/events"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

EN_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

OUTCOMES = {"win", "loss", "draw", "nc"}


class SourceError(RuntimeError):
    """Ошибка обращения к официальному источнику."""


class SourceNotFound(SourceError):
    """Страница не найдена (404)."""


_thread_state = threading.local()


def _session() -> requests.Session:
    session = getattr(_thread_state, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
        adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12, max_retries=0)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _thread_state.session = session
    return session


def fetch_html(url: str, params: dict[str, Any] | None = None, *, retries: int = 3, timeout: float = 25.0) -> str:
    """Загружает HTML с повторами при временных ошибках."""
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = _session().get(url, params=params, timeout=timeout)
            if response.status_code == 200:
                response.encoding = response.encoding or "utf-8"
                return response.text
            if response.status_code == 404:
                raise SourceNotFound(f"404: {response.url}")
            if response.status_code in (429, 500, 502, 503, 504):
                last_error = SourceError(f"HTTP {response.status_code}: {response.url}")
                if attempt < retries:
                    retry_after = response.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else 1.2 * (attempt + 1)
                    time.sleep(min(delay, 8.0))
                    continue
            raise SourceError(f"HTTP {response.status_code}: {response.url}")
        except SourceNotFound:
            raise
        except requests.RequestException as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise SourceError(f"Сетевая ошибка: {exc}") from exc
    raise SourceError(str(last_error) if last_error else "Не удалось загрузить страницу")


# ---------------------------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------------------------

def clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Tag):
        value = value.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", str(value)).strip()


def absolute_url(url: str | None, base: str = BASE_URL) -> str | None:
    if not url:
        return None
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return base.rstrip("/") + url
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urljoin(base, url)


def is_placeholder_image(url: str | None) -> bool:
    if not url:
        return True
    low = url.lower()
    return any(
        marker in low
        for marker in (
            "no-profile-image",
            "no-image",
            "silhouette",
            "placeholder",
            "default",
        )
    )


def parse_record(text: str | None) -> tuple[int | None, int | None, int | None]:
    match = re.search(r"(\d+)\s*-\s*(\d+)\s*-\s*(\d+)", text or "")
    if not match:
        return None, None, None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def parse_int(value: Any) -> int | None:
    text = clean_text(value).replace(",", "")
    match = re.search(r"-?\d+", text)
    return int(match.group(0)) if match else None


def parse_float(value: Any) -> float | None:
    text = clean_text(value).replace(",", ".")
    # Убираем знак процента, но не путаем его с числом.
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def parse_height_in(value: str) -> float | None:
    text = clean_text(value)
    if not text:
        return None
    feet_inches = re.search(r"(\d+)\s*'\s*(\d+(?:\.\d+)?)?", text)
    if feet_inches:
        return float(feet_inches.group(1)) * 12 + float(feet_inches.group(2) or 0)
    return parse_float(text)


def normalize_time(value: str | None) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    match = re.fullmatch(r"(\d+):(\d{1,2})", text)
    if not match:
        return text
    minutes, seconds = int(match.group(1)), int(match.group(2))
    return f"{minutes}:{seconds:02d}"


def slug_from_url(url: str | None, marker: str) -> str | None:
    if not url:
        return None
    path = urlparse(absolute_url(url) or url).path
    parts = [part for part in path.split("/") if part]
    if marker in parts:
        idx = parts.index(marker)
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return parts[-1] if parts else None


def parse_card_date(text: str | None) -> str | None:
    """'Aug. 15, 2026' -> '2026-08-15'."""
    if not text:
        return None
    match = re.search(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", text)
    if not match:
        return None
    month = EN_MONTHS.get(match.group(1)[:3].lower())
    if not month:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2))).isoformat()
    except ValueError:
        return None


def event_name_from_slug(slug: str | None) -> str | None:
    if not slug:
        return None
    if re.fullmatch(r"ufc-\d+", slug):
        return "UFC " + slug.split("-")[1]
    if slug.startswith("ufc-fight-night"):
        return "UFC Fight Night"
    if slug.startswith("ufc-on-espn"):
        return "UFC on ESPN"
    if slug.startswith("ufc-on-fox"):
        return "UFC on Fox"
    if slug.startswith("ufc-on-fuel"):
        return "UFC on Fuel TV"
    if slug.startswith("ufc-on-abc"):
        return "UFC on ABC"
    if slug.startswith("ufc-freedom"):
        return "UFC Freedom"
    if slug.startswith("ufc-"):  # например ufc-330 и т.п.
        tail = slug[4:]
        if tail.isdigit():
            return f"UFC {tail}"
    return slug.replace("-", " ").title()


# ---------------------------------------------------------------------------
# Список бойцов
# ---------------------------------------------------------------------------

def parse_athletes_listing(html: str) -> tuple[list[dict[str, Any]], int | None]:
    soup = BeautifulSoup(html, "lxml")
    total_el = soup.select_one(".althelete-total")
    total = None
    if total_el:
        match = re.search(r"(\d+)", clean_text(total_el))
        total = int(match.group(1)) if match else None

    athletes: list[dict[str, Any]] = []
    for card in soup.select("div.node--type-athlete"):
        name_el = card.select_one(".c-listing-athlete__name")
        name = clean_text(name_el)
        link = card.select_one('a[href*="/athlete/"]')
        href = absolute_url(link.get("href")) if link else None
        slug = slug_from_url(href, "athlete")
        if not name or not slug:
            continue

        nick_el = card.select_one(".c-listing-athlete__nickname")
        nickname = clean_text(nick_el).strip('"').strip("“”").strip("'").strip()
        if not nickname:
            nickname = None

        title_el = card.select_one(".c-listing-athlete__title")
        divisions: list[str] = []
        if title_el:
            for item in title_el.select(".field__item"):
                value = clean_text(item)
                if value and value not in divisions:
                    divisions.append(value)
        division = " / ".join(divisions) if divisions else None

        record_el = card.select_one(".c-listing-athlete__record")
        record_raw = clean_text(record_el) or None
        wins, losses, draws = parse_record(record_raw)

        image_url = None
        for img in card.find_all("img"):
            candidate = absolute_url(img.get("src"))
            if not is_placeholder_image(candidate):
                image_url = candidate
                break

        athletes.append(
            {
                "slug": slug,
                "name": name,
                "nickname": nickname,
                "division": division,
                "record_raw": record_raw,
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "image_url": image_url,
                "profile_url": href or f"{BASE_URL}/athlete/{slug}",
            }
        )
    return athletes, total


def fetch_athletes_page(page: int) -> str:
    params = {"page": page} if page > 0 else None
    return fetch_html(ATHLETES_URL, params=params)


# ---------------------------------------------------------------------------
# Профиль бойца
# ---------------------------------------------------------------------------

HERO_STAT_KEYS = (
    ("streak", "win_streak"),
    ("knockout", "ko_wins"),
    ("submission", "sub_wins"),
    ("first round", "first_round_finishes"),
)


def _parse_target_stats(raw_html: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for part, label in (("head", "Head"), ("body", "Body"), ("leg", "Legs")):
        value_match = re.search(
            rf'id="e-stat-body_x5F__x5F_{part}_value"[^>]*>([^<]*)<', raw_html
        )
        pct_match = re.search(
            rf'id="e-stat-body_x5F__x5F_{part}_percent"[^>]*>([^<]*)<', raw_html
        )
        value = parse_int(value_match.group(1)) if value_match else None
        pct = parse_int(pct_match.group(1)) if pct_match else None
        if value is not None:
            result.append({"label": label, "value": value, "pct": pct})
    return result


def parse_athlete_stats(soup: BeautifulSoup, raw_html: str) -> dict[str, Any]:
    stats: dict[str, Any] = {}

    for block in soup.select("div.stats-records"):
        # Процентные показатели (Striking accuracy / Takedown Accuracy).
        for title_el in block.select(".c-overlap--stats__title"):
            wrapper = title_el.find_parent(class_="c-overlap__inner") or title_el.parent
            title = clean_text(title_el).lower()
            values: list[int | None] = []
            for dl in wrapper.select("dl.c-overlap__stats") if wrapper else []:
                dd = dl.select_one("dd")
                values.append(parse_int(clean_text(dd)))
            if len(values) >= 2 and values[0] is not None and values[1] is not None:
                landed, attempted = values[0], values[1]
                pct = round(landed / attempted * 100) if attempted else None
                if "striking accuracy" in title:
                    stats["striking_accuracy"] = {"landed": landed, "attempted": attempted, "pct": pct}
                elif "takedown accuracy" in title:
                    stats["takedown_accuracy"] = {"landed": landed, "attempted": attempted, "pct": pct}

        # Сравнительные метрики.
        for group in block.select(".c-stat-compare__group"):
            label_el = group.select_one(".c-stat-compare__label")
            number_el = group.select_one(".c-stat-compare__number")
            if not label_el or not number_el:
                continue
            label = clean_text(label_el)
            text = clean_text(number_el)
            mapping = {
                "Sig. Str. Landed": ("sig_str_landed_per_min", parse_float),
                "Sig. Str. Absorbed": ("sig_str_absorbed_per_min", parse_float),
                "Takedown avg": ("takedown_avg", parse_float),
                "Submission avg": ("submission_avg", parse_float),
                "Sig. Str. Defense": ("sig_str_defense_pct", parse_float),
                "Takedown Defense": ("takedown_defense_pct", parse_float),
                "Knockdown Avg": ("knockdown_avg", parse_float),
            }
            if label == "Average fight time":
                stats["avg_fight_time"] = text or None
            elif label in mapping:
                key, parser = mapping[label]
                value = parser(text)
                if value is not None:
                    if isinstance(value, float) and value.is_integer() and "pct" in key:
                        value = int(value)
                    stats[key] = value

        # Трёхсекционные диаграммы.
        for chart in block.select(".c-stat-3bar"):
            title_el = chart.select_one(".c-stat-3bar__title")
            if not title_el:
                continue
            title = clean_text(title_el).lower()
            items: list[dict[str, Any]] = []
            for group in chart.select(".c-stat-3bar__group"):
                label = clean_text(group.select_one(".c-stat-3bar__label"))
                value_text = clean_text(group.select_one(".c-stat-3bar__value"))
                if not label:
                    continue
                match = re.search(r"([\d.]+)\s*\(\s*(\d+)\s*%\s*\)", value_text)
                value = parse_float(match.group(1)) if match else parse_float(value_text)
                pct = int(match.group(2)) if match else None
                items.append({"label": label, "value": value, "pct": pct})
            if "by position" in title:
                stats["position"] = items
            elif "win by method" in title:
                stats["methods"] = items

    target = _parse_target_stats(raw_html)
    if target:
        stats["target"] = target
    return stats


def parse_athlete_page(html: str, expected_slug: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Возвращает (данные профиля, бои на текущей странице истории)."""
    soup = BeautifulSoup(html, "lxml")
    hero = soup.select_one(".hero-profile")
    if hero is None:
        raise SourceError("Страница бойца не содержит профиль (возможно, боец не найден)")

    canonical = soup.select_one('link[rel="canonical"]')
    slug = expected_slug or slug_from_url(canonical.get("href") if canonical else None, "athlete")
    if not slug:
        raise SourceError("Не удалось определить slug бойца")

    name = clean_text(hero.select_one(".hero-profile__name"))
    if not name:
        raise SourceError("Не удалось определить имя бойца")

    tags = [clean_text(tag) for tag in hero.select(".hero-profile__tag") if clean_text(tag)]
    division_raw = clean_text(hero.select_one(".hero-profile__division-title"))
    division = re.sub(r"\s+Division$", "", division_raw).strip() or None
    record_raw = clean_text(hero.select_one(".hero-profile__division-body")) or None
    wins, losses, draws = parse_record(record_raw)

    hero_img = hero.select_one(".hero-profile__image")
    hero_image_url = absolute_url(hero_img.get("src")) if hero_img else None
    if is_placeholder_image(hero_image_url):
        hero_image_url = None

    info: dict[str, Any] = {
        "slug": slug,
        "name": name,
        "division": division,
        "record_raw": record_raw,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "hero_image_url": hero_image_url,
        "profile_url": f"{BASE_URL}/athlete/{slug}",
        "tags": tags,
        "nickname": None,
        "win_streak": None,
        "ko_wins": None,
        "sub_wins": None,
        "first_round_finishes": None,
    }

    for stat in hero.select(".hero-profile__stat"):
        label = clean_text(stat.select_one(".hero-profile__stat-text")).lower()
        number = parse_int(clean_text(stat.select_one(".hero-profile__stat-numb")))
        for needle, key in HERO_STAT_KEYS:
            if needle in label:
                info[key] = number
                break

    # Биография.
    bio_map = {
        "status": "status",
        "place of birth": "place_of_birth",
        "trains at": "trains_at",
        "fighting style": "fighting_style",
        "octagon debut": "octagon_debut",
    }
    for field in soup.select(".c-bio--athlete .c-bio__field"):
        label_el = field.select_one(".c-bio__label")
        text_el = field.select_one(".c-bio__text")
        if not label_el or not text_el:
            continue
        label = clean_text(label_el).lower()
        text = clean_text(text_el)
        if not text:
            continue
        if label in bio_map:
            info[bio_map[label]] = text
        elif label == "age":
            info["age"] = parse_int(text)
        elif label == "height":
            info["height_in"] = parse_height_in(text)
        elif label == "weight":
            info["weight_raw"] = text
        elif label == "reach":
            info["reach_in"] = parse_float(text)
        elif label == "leg reach":
            info["leg_reach_in"] = parse_float(text)

    status = info.get("status")
    info["is_active"] = 1 if status and status.strip().lower() == "active" else (0 if status else None)

    info["stats"] = parse_athlete_stats(soup, html)
    fights = parse_fight_results_page(html, slug)
    return info, fights


def parse_fight_results_page(html: str, athlete_slug: str) -> list[dict[str, Any]]:
    """Парсит карточки истории боёв (одна страница выдачи)."""
    soup = BeautifulSoup(html, "lxml")
    fights: list[dict[str, Any]] = []

    for card in soup.select("article.c-card-event--athlete-results"):
        corners: dict[str, dict[str, Any]] = {}
        for color in ("red", "blue"):
            wrap = card.select_one(f".c-card-event--athlete-results__{color}-image")
            if not wrap:
                corners[color] = {}
                continue
            link = wrap.select_one('a[href*="/athlete/"]')
            href = absolute_url(link.get("href")) if link else None
            img = wrap.select_one("img")
            image = absolute_url(img.get("src")) if img else None
            alt = clean_text(img.get("alt")) if img else ""
            classes = set(wrap.get("class") or [])
            outcome = next((value for value in OUTCOMES if value in classes), None)
            corners[color] = {
                "slug": slug_from_url(href, "athlete"),
                "image": None if is_placeholder_image(image) else image,
                "alt": alt or "",
                "outcome": outcome,
            }

        # Определяем, в каком углу находится текущий боец.
        own_color = None
        for color in ("red", "blue"):
            if corners[color].get("slug") == athlete_slug:
                own_color = color
                break
        if own_color is None:
            # Иногда slug в ссылке может отличаться; ищем по подстроке.
            for color in ("red", "blue"):
                other = corners[color].get("slug") or ""
                if other and (other in athlete_slug or athlete_slug in other):
                    own_color = color
                    break
        if own_color is None:
            continue
        other_color = "blue" if own_color == "red" else "red"
        own, opponent = corners[own_color], corners[other_color]

        # Полные имена из alt, иначе — из заголовка.
        headline_links = card.select(".c-card-event--athlete-results__headline a[href*='/athlete/']")
        headline_names: dict[str, str] = {}
        for link in headline_links:
            side_slug = slug_from_url(link.get("href"), "athlete")
            if side_slug:
                headline_names[side_slug] = clean_text(link)

        opponent_slug = opponent.get("slug")
        opponent_name = opponent.get("alt") or headline_names.get(opponent_slug or "", "")
        if not opponent_name and own.get("alt"):
            # Если alt текущего бойца есть, имя соперника в alt второго угла.
            opponent_name = opponent.get("alt") or ""
        if not opponent_name:
            opponent_name = opponent_slug.replace("-", " ").title() if opponent_slug else "Соперник"

        date_el = card.select_one(".c-card-event--athlete-results__date")
        date_text = clean_text(date_el) or None
        fight_date = parse_card_date(date_text)

        results: dict[str, str] = {}
        for item in card.select(".c-card-event--athlete-results__result"):
            label = clean_text(item.select_one(".c-card-event--athlete-results__result-label")).lower()
            value = clean_text(item.select_one(".c-card-event--athlete-results__result-text"))
            if label:
                results[label] = value

        round_value = parse_int(results.get("round")) if results.get("round") else None
        fight_time = normalize_time(results.get("time")) if results.get("time") else None
        method = results.get("method") or None

        event_link = card.select_one('a[href*="/event/"]')
        event_href = absolute_url(event_link.get("href")) if event_link else None
        event_slug = slug_from_url(event_href, "event")
        fight_id = None
        if event_href and urlparse(event_href).fragment:
            fight_id = urlparse(event_href).fragment

        fights.append(
            {
                "fight_date": fight_date,
                "date_text": date_text,
                "opponent_slug": opponent_slug,
                "opponent_name": opponent_name,
                "opponent_image": opponent.get("image"),
                "outcome": own.get("outcome"),
                "round": round_value,
                "time": fight_time,
                "method": method,
                "event_slug": event_slug,
                "event_name": event_name_from_slug(event_slug),
                "event_url": event_href,
                "fight_id": fight_id,
                "corner": own_color,
            }
        )
    return fights


def fetch_athlete_detail(slug: str, *, max_pages: int = 40) -> dict[str, Any]:
    """Загружает профиль бойца и всю доступную историю боёв в UFC."""
    profile_url = f"{BASE_URL}/athlete/{slug}"
    first_html = fetch_html(profile_url)
    info, fights = parse_athlete_page(first_html, slug)
    all_fights: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def add_fights(items: list[dict[str, Any]]) -> int:
        added = 0
        for item in items:
            key = (
                item.get("fight_date"),
                item.get("date_text"),
                item.get("opponent_slug"),
                item.get("event_slug"),
                item.get("round"),
                item.get("time"),
                item.get("method"),
                item.get("outcome"),
            )
            if key in seen:
                continue
            seen.add(key)
            all_fights.append(item)
            added += 1
        return added

    add_fights(fights)
    page = 1
    pages_fetched = 1
    while page < max_pages:
        try:
            page_html = fetch_html(profile_url, params={"page": page})
        except SourceNotFound:
            break
        page_fights = parse_fight_results_page(page_html, slug)
        pages_fetched += 1
        if not page_fights:
            break
        if add_fights(page_fights) == 0:
            break
        page += 1

    info["fights"] = all_fights
    info["pages_fetched"] = pages_fetched
    return info


# ---------------------------------------------------------------------------
# Рейтинги
# ---------------------------------------------------------------------------

def _parse_rank_change(raw: str) -> tuple[int | None, str]:
    if not raw:
        return 0, ""
    inc = re.search(r"increased by\s+(\d+)", raw, re.I)
    if inc:
        return int(inc.group(1)), f"▲{inc.group(1)}"
    dec = re.search(r"decreased by\s+(\d+)", raw, re.I)
    if dec:
        return -int(dec.group(1)), f"▼{dec.group(1)}"
    if raw.strip().upper() == "NR":
        return None, "NEW"
    return None, raw.strip()


def parse_rankings(html: str) -> list[dict[str, Any]]:
    """Парсит официальные рейтинги UFC (P4P и все дивизионы)."""
    soup = BeautifulSoup(html, "lxml")
    view = soup.select_one(".view-athlete-rankings")
    if view is None:
        raise SourceError("На странице рейтингов не найден список")

    groups: list[dict[str, Any]] = []
    for grouping in view.select(".view-grouping"):
        header = grouping.select_one(".view-grouping-header")
        group_name = clean_text(header)
        if not group_name:
            continue

        champion = None
        cap = grouping.select_one(".rankings--athlete--champion")
        if cap:
            link = cap.select_one("h5 a")
            champ_name = clean_text(link)
            champ_slug = slug_from_url(link.get("href"), "athlete") if link else None
            sub = clean_text(cap.select_one("h6"))
            img = cap.find("img")
            champ_img = absolute_url(img.get("src")) if img else None
            if champ_name and champ_slug and "champion" in sub.lower():
                champion = {
                    "slug": champ_slug,
                    "name": champ_name,
                    "image": None if is_placeholder_image(champ_img) else champ_img,
                }

        rows: list[dict[str, Any]] = []
        for tr in grouping.select("tbody tr"):
            rank_el = tr.select_one(".views-field-weight-class-rank")
            link = tr.select_one(".views-field-title a")
            change_el = tr.select_one(".views-field-weight-class-rank-change")
            rank = parse_int(clean_text(rank_el)) if rank_el else None
            row_name = clean_text(link)
            row_slug = slug_from_url(link.get("href"), "athlete") if link else None
            if rank is None or not row_name or not row_slug:
                continue
            change_raw = clean_text(change_el)
            delta, label = _parse_rank_change(change_raw)
            rows.append(
                {
                    "rank": rank,
                    "slug": row_slug,
                    "name": row_name,
                    "change_raw": change_raw or None,
                    "change_delta": delta,
                    "change_label": label or None,
                }
            )
        groups.append({"name": group_name, "champion": champion, "rows": rows})
    return groups


def fetch_rankings_html() -> str:
    return fetch_html(RANKINGS_URL)


# ---------------------------------------------------------------------------
# События
# ---------------------------------------------------------------------------

def _event_status(article: Tag) -> str:
    parent = article.find_parent(id=lambda value: value in ("events-list-upcoming", "events-list-past"))
    if parent is not None and parent.get("id") == "events-list-past":
        return "past"
    return "upcoming"


def parse_events_listing(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "lxml")
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    for article in soup.select("article.c-card-event--result"):
        headline_el = article.select_one(".c-card-event--result__headline")
        link = article.select_one(".c-card-event--result__headline a[href*='/event/']") or article.select_one(
            "a[href*='/event/']"
        )
        if not link:
            continue
        href = absolute_url(link.get("href"))
        slug = slug_from_url(href, "event")
        if not slug or slug in seen:
            continue
        seen.add(slug)

        headline = clean_text(headline_el) or clean_text(link)
        status = _event_status(article)

        date_box = article.select_one(".c-card-event--result__date")
        raw_date = clean_text(date_box)
        date_text = re.sub(r"\s*/\s*(Main Card|Prelims|Early Prelims)\s*$", "", raw_date).strip() or None
        date_ts = None
        if date_box:
            for attr in ("data-main-card-timestamp", "data-prelims-card-timestamp", "data-early-card-timestamp"):
                value = date_box.get(attr)
                if value and str(value).strip().isdigit():
                    date_ts = int(str(value).strip())
                    break

        loc = article.select_one(".c-card-event--result__location")
        venue = city = country = None
        location = None
        if loc:
            venue = clean_text(loc.select_one(".field--name-taxonomy-term-title h5")) or clean_text(
                loc.select_one("h5")
            ) or None
            locality = clean_text(loc.select_one(".locality"))
            region = clean_text(loc.select_one(".administrative-area"))
            country = clean_text(loc.select_one(".country")) or None
            city = ", ".join(part for part in (locality, region) if part) or None
            location = ", ".join(part for part in (venue, city, country) if part) or None
            if not location:
                location = clean_text(loc) or None

        image_url = None
        img = article.select_one(".c-card--red-blue img, .fight-card-tickets img")
        if img:
            candidate = absolute_url(img.get("src"))
            image_url = None if is_placeholder_image(candidate) else candidate

        events.append(
            {
                "slug": slug,
                "name": None,
                "headline": headline or None,
                "status": status,
                "date_ts": date_ts,
                "date_text": date_text,
                "time_text": None,
                "venue": venue,
                "city": city,
                "country": country,
                "location": location,
                "image_url": image_url,
                "detail_url": href or f"{BASE_URL}/event/{slug}",
            }
        )
    return events


def fetch_events_listing() -> list[dict[str, Any]]:
    return parse_events_listing(fetch_html(EVENTS_URL))


def _clean_venue_text(text: str) -> str | None:
    text = clean_text(text)
    if not text:
        return None
    # "Scotiabank Arena, Toronto Canada" -> "Scotiabank Arena, Toronto, Canada"
    text = re.sub(r"\s*,\s*", ", ", text)
    return text


def parse_event_page(html: str, expected_slug: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    soup = BeautifulSoup(html, "lxml")
    canonical = soup.select_one('link[rel="canonical"]')
    slug = expected_slug or slug_from_url(canonical.get("href") if canonical else None, "event")
    if not slug:
        raise SourceError("Не удалось определить slug события")

    title_el = soup.select_one(".c-hero__headline-prefix h1") or soup.find("h1")
    name = clean_text(title_el) or event_name_from_slug(slug)
    headline = clean_text(soup.select_one(".c-hero__headline")) or None

    suffix = soup.select_one(".c-hero__headline-suffix")
    date_ts = None
    time_text = None
    if suffix:
        time_text = clean_text(suffix) or None
        raw_ts = suffix.get("data-timestamp")
        if raw_ts and str(raw_ts).strip().isdigit():
            date_ts = int(str(raw_ts).strip())
    if date_ts is None:
        # Иногда дата есть только в hero-fixed-bar.
        for el in soup.select("[data-timestamp]"):
            raw_ts = el.get("data-timestamp")
            if raw_ts and str(raw_ts).strip().isdigit():
                date_ts = int(str(raw_ts).strip())
                time_text = time_text or clean_text(el) or None
                break

    venue_el = soup.select_one(".c-hero__text .field--name-venue") or soup.select_one(".c-hero__text")
    location = _clean_venue_text(clean_text(venue_el)) if venue_el else None
    venue = None
    if location:
        venue = location.split(",", 1)[0].strip() or None

    image_url = None
    hero_pic = soup.select_one(".c-hero__image picture") or soup.select_one(".c-hero__image img")
    if hero_pic:
        source = hero_pic.find("source") if isinstance(hero_pic, Tag) else None
        if source and source.get("srcset"):
            image_url = source.get("srcset").split(",")[0].strip().split(" ")[0]
        img = hero_pic if hero_pic.name == "img" else hero_pic.find("img")
        if not image_url and img:
            image_url = img.get("src")
        image_url = absolute_url(image_url)

    event = {
        "slug": slug,
        "name": name,
        "headline": headline,
        "date_ts": date_ts,
        "time_text": time_text,
        "venue": venue,
        "location": location,
        "image_url": image_url,
        "detail_url": f"{BASE_URL}/event/{slug}",
    }

    fights: list[dict[str, Any]] = []
    for order, node in enumerate(soup.select(".c-listing-fight"), start=1):
        fmid = node.get("data-fmid") or None
        if not fmid:
            continue

        segment = "Main Card"
        for parent in node.parents:
            pid = parent.get("id") if isinstance(parent, Tag) else None
            if pid == "main-card":
                segment = "Main Card"
                break
            if pid == "prelims-card":
                segment = "Prelims"
                break
            if pid == "early-prelims":
                segment = "Early Prelims"
                break

        label_el = node.select_one(".c-listing-fight__class-text")
        bout_label = clean_text(label_el) or None
        weight_class = None
        is_title = False
        if bout_label:
            is_title = bool(re.search(r"title\s+bout", bout_label, re.I))
            weight_class = re.sub(r"\s+(?:Interim\s+)?Title\s+Bout\s*$", "", bout_label, flags=re.I)
            weight_class = re.sub(r"\s+Bout\s*$", "", weight_class, flags=re.I).strip() or None

        corner_data: dict[str, dict[str, Any]] = {}
        for color in ("red", "blue"):
            corner = node.select_one(f".c-listing-fight__corner--{color}")
            name_el = node.select_one(f".c-listing-fight__corner-name--{color}")
            link = name_el.select_one("a[href*='/athlete/']") if name_el else None
            href = absolute_url(link.get("href")) if link else None
            given = clean_text(name_el.select_one(".c-listing-fight__corner-given-name")) if name_el else ""
            family = clean_text(name_el.select_one(".c-listing-fight__corner-family-name")) if name_el else ""
            full_name = " ".join(part for part in (given, family) if part).strip() or clean_text(name_el) or None
            img = corner.select_one("img") if corner else None
            image = absolute_url(img.get("src")) if img else None
            outcome = None
            if corner:
                outcome_el = corner.select_one('[class*="c-listing-fight__outcome--"]')
                if outcome_el:
                    for cls in outcome_el.get("class") or []:
                        if "c-listing-fight__outcome--" in cls:
                            candidate = cls.split("--")[-1].strip().lower()
                            if candidate in OUTCOMES:
                                outcome = candidate
            corner_data[color] = {
                "slug": slug_from_url(href, "athlete"),
                "name": full_name,
                "image": None if is_placeholder_image(image) else image,
                "outcome": outcome,
            }

        rank_els = node.select(".c-listing-fight__ranks-row .c-listing-fight__corner-rank")
        ranks: list[str | None] = []
        for el in rank_els[:2]:
            text = clean_text(el)
            ranks.append(text if text else None)
        while len(ranks) < 2:
            ranks.append(None)

        results_el = node.select_one(".c-listing-fight__results--desktop") or node.select_one(
            ".js-listing-fight__results"
        )
        round_value = None
        fight_time = None
        method = None
        if results_el:
            round_text = clean_text(results_el.select_one(".c-listing-fight__result-text.round"))
            time_text_fight = clean_text(results_el.select_one(".c-listing-fight__result-text.time"))
            method_text = clean_text(results_el.select_one(".c-listing-fight__result-text.method"))
            round_value = parse_int(round_text) if round_text else None
            fight_time = normalize_time(time_text_fight) if time_text_fight else None
            method = method_text or None

        awards = [
            clean_text(el)
            for el in node.select(".c-listing-fight__banner--award .text")
            if clean_text(el)
        ]

        odds_els = node.select(".c-listing-fight__odds-row .c-listing-fight__odds-amount")
        odds = [clean_text(el) or None for el in odds_els[:2]]
        while len(odds) < 2:
            odds.append(None)
        # Прочерк означает отсутствие котировки.
        odds = [None if value in ("-", "—", "") else value for value in odds]

        country_red = clean_text(
            node.select_one(".c-listing-fight__odds-row .c-listing-fight__country--red .c-listing-fight__country-text")
        ) or None
        country_blue = clean_text(
            node.select_one(".c-listing-fight__odds-row .c-listing-fight__country--blue .c-listing-fight__country-text")
        ) or None

        red, blue = corner_data["red"], corner_data["blue"]
        winner_corner = None
        if red["outcome"] == "win":
            winner_corner = "red"
        elif blue["outcome"] == "win":
            winner_corner = "blue"
        elif red["outcome"] == "draw" and blue["outcome"] == "draw":
            winner_corner = "draw"
        elif "nc" in (red["outcome"], blue["outcome"]):
            winner_corner = "nc"

        fights.append(
            {
                "fmid": str(fmid),
                "bout_order": order,
                "segment": segment,
                "weight_class": weight_class,
                "bout_label": bout_label,
                "is_title": 1 if is_title else 0,
                "red_slug": red["slug"],
                "red_name": red["name"],
                "red_rank": ranks[0],
                "red_image": red["image"],
                "red_country": country_red,
                "red_odds": odds[0],
                "blue_slug": blue["slug"],
                "blue_name": blue["name"],
                "blue_rank": ranks[1],
                "blue_image": blue["image"],
                "blue_country": country_blue,
                "blue_odds": odds[1],
                "winner_corner": winner_corner,
                "round": round_value,
                "time": fight_time,
                "method": method,
                "awards": awards,
                "status": node.get("data-status") or None,
            }
        )

    return event, fights


def fetch_event_detail(slug: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    html = fetch_html(f"{BASE_URL}/event/{slug}")
    return parse_event_page(html, slug)
