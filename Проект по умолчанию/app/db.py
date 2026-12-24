"""SQLite-хранилище приложения."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"


def db_path() -> Path:
    env = os.environ.get("OCTAGON_DB")
    if env:
        return Path(env)
    return DEFAULT_DATA_DIR / "octagon.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: str | Path | None = None, *, readonly: bool = False) -> sqlite3.Connection:
    target = Path(path) if path else db_path()
    if not readonly:
        target.parent.mkdir(parents=True, exist_ok=True)
    uri = target.resolve().as_uri() + ("?mode=ro" if readonly else "")
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS athletes (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    search_key TEXT,
    nickname TEXT,
    division TEXT,
    record_raw TEXT,
    wins INTEGER DEFAULT 0,
    losses INTEGER DEFAULT 0,
    draws INTEGER DEFAULT 0,
    image_url TEXT,
    profile_url TEXT,
    hero_image_url TEXT,
    status TEXT,
    is_active INTEGER,
    age INTEGER,
    height_in REAL,
    weight_raw TEXT,
    reach_in REAL,
    leg_reach_in REAL,
    place_of_birth TEXT,
    trains_at TEXT,
    fighting_style TEXT,
    octagon_debut TEXT,
    win_streak INTEGER,
    ko_wins INTEGER,
    sub_wins INTEGER,
    first_round_finishes INTEGER,
    stats_json TEXT,
    tags_json TEXT,
    listing_synced_at TEXT,
    detail_synced_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_athletes_name ON athletes(name);
CREATE INDEX IF NOT EXISTS idx_athletes_search ON athletes(search_key);
CREATE INDEX IF NOT EXISTS idx_athletes_division ON athletes(division);

CREATE TABLE IF NOT EXISTS rankings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_slug TEXT NOT NULL,
    group_name TEXT NOT NULL,
    category TEXT NOT NULL,
    gender TEXT NOT NULL,
    weight_class TEXT,
    rank INTEGER NOT NULL,
    athlete_slug TEXT NOT NULL,
    athlete_name TEXT NOT NULL,
    athlete_image TEXT,
    change_raw TEXT,
    change_delta INTEGER,
    change_label TEXT,
    is_champion INTEGER DEFAULT 0,
    position INTEGER DEFAULT 0,
    synced_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_rankings_group ON rankings(group_slug, rank);
CREATE INDEX IF NOT EXISTS idx_rankings_athlete ON rankings(athlete_slug);

CREATE TABLE IF NOT EXISTS events (
    slug TEXT PRIMARY KEY,
    name TEXT,
    headline TEXT,
    status TEXT CHECK(status IN ('upcoming', 'past')),
    date_ts INTEGER,
    date_text TEXT,
    time_text TEXT,
    venue TEXT,
    city TEXT,
    country TEXT,
    location TEXT,
    image_url TEXT,
    detail_url TEXT,
    card_synced_at TEXT,
    listing_synced_at TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_events_status_date ON events(status, date_ts);

CREATE TABLE IF NOT EXISTS event_fights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_slug TEXT NOT NULL,
    fmid TEXT,
    bout_order INTEGER DEFAULT 0,
    segment TEXT,
    weight_class TEXT,
    bout_label TEXT,
    is_title INTEGER DEFAULT 0,
    red_slug TEXT,
    red_name TEXT,
    red_rank TEXT,
    red_image TEXT,
    red_country TEXT,
    red_odds TEXT,
    blue_slug TEXT,
    blue_name TEXT,
    blue_rank TEXT,
    blue_image TEXT,
    blue_country TEXT,
    blue_odds TEXT,
    winner_corner TEXT,
    round INTEGER,
    time TEXT,
    method TEXT,
    awards_json TEXT,
    status TEXT,
    FOREIGN KEY (event_slug) REFERENCES events(slug) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_event_fights_event ON event_fights(event_slug, bout_order);

CREATE TABLE IF NOT EXISTS fighter_fights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    athlete_slug TEXT NOT NULL,
    fight_order INTEGER DEFAULT 0,
    fight_date TEXT,
    date_text TEXT,
    opponent_slug TEXT,
    opponent_name TEXT,
    opponent_image TEXT,
    outcome TEXT,
    round INTEGER,
    time TEXT,
    method TEXT,
    broadcast TEXT,
    event_slug TEXT,
    event_name TEXT,
    event_url TEXT,
    fight_id TEXT,
    corner TEXT
);

CREATE INDEX IF NOT EXISTS idx_fighter_fights_athlete ON fighter_fights(athlete_slug, fight_order);

CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT,
    started_at TEXT,
    finished_at TEXT,
    status TEXT,
    message TEXT
);
"""


def init_db(path: str | Path | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def get_all_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}


def start_sync_log(conn: sqlite3.Connection, scope: str) -> int:
    cur = conn.execute(
        "INSERT INTO sync_log(scope, started_at, status) VALUES(?, ?, 'running')",
        (scope, utc_now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_sync_log(
    conn: sqlite3.Connection, log_id: int, status: str, message: str = ""
) -> None:
    conn.execute(
        "UPDATE sync_log SET finished_at = ?, status = ?, message = ? WHERE id = ?",
        (utc_now(), status, message[:4000], log_id),
    )
    conn.commit()
