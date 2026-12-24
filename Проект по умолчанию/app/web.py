"""Flask-приложение «ОКТАГОН»: страницы и JSON API."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from flask import Flask, abort, g, jsonify, redirect, render_template, request, url_for

from . import data as repo
from . import sync_service, ufc_source
from . import __version__ as APP_VERSION
from .constants import SOURCE_NAME, SOURCE_URL, division_ru
from .db import connect, init_db

# ---------------------------------------------------------------------------
# Вспомогательные преобразования для JSON
# ---------------------------------------------------------------------------


def _fighter_public(view: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "slug", "name", "nickname", "division", "division_ru", "division_short", "division_slug",
        "record_display", "wins", "losses", "draws", "photo", "url", "badges", "is_ranked",
        "is_champion", "is_detailed", "status", "age", "height_in", "reach_in", "place_of_birth",
        "trains_at", "fighting_style", "tags", "detail_synced_at", "source_url", "best_position",
        "p4p_men", "p4p_women", "division_ranks", "champions",
    )
    payload = {key: view.get(key) for key in keys}
    entry = view.get("rank_entry") or {}
    payload["p4p_men"] = entry.get("p4p_men")
    payload["p4p_women"] = entry.get("p4p_women")
    payload["division_ranks"] = entry.get("division_ranks") or []
    payload["champions"] = entry.get("champions") or []
    payload["nickname"] = view.get("nickname") or None
    return payload


def _fight_public(fight: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "fid", "fmid", "event_slug", "event_name", "event_url", "url", "segment", "segment_ru",
        "weight_class", "weight_display", "bout_label", "is_title", "is_interim", "is_upcoming",
        "has_result", "red", "blue", "method_ru", "round", "time", "awards", "winner_corner",
    )
    return {key: fight.get(key) for key in keys}


def _event_public(event: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "slug", "name", "headline", "status", "is_upcoming", "url", "source_url", "date",
        "location_line", "venue", "city", "country", "image_url", "fights_count", "title_fights",
    )
    return {key: event.get(key) for key in keys}


# ---------------------------------------------------------------------------
# Фабрика приложения
# ---------------------------------------------------------------------------


def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["JSON_AS_ASCII"] = False
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True
    app.jinja_env.globals["division_ru"] = division_ru
    app.jinja_env.globals["method_ru"] = repo.method_ru

    init_db()

    @app.before_request
    def _open_db() -> None:
        g.db = connect()

    @app.teardown_request
    def _close_db(exc: BaseException | None) -> None:
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.context_processor
    def _inject_globals() -> dict[str, Any]:
        try:
            meta = repo.get_common_meta(g.db)
        except Exception:  # noqa: BLE001
            meta = {"data_updated_label": "—", "data_updated_full": "—"}
        return {
            "app_name": "ОКТАГОН",
            "app_version": APP_VERSION,
            "source_name": SOURCE_NAME,
            "source_url": SOURCE_URL,
            "meta": meta,
            "current_path": request.path,
            "current_year": datetime.now(timezone.utc).year,
            "is_api": request.path.startswith("/api/"),
        }

    @app.after_request
    def _headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        return response

    # ------------------------------------------------------------------
    # Страницы
    # ------------------------------------------------------------------

    @app.get("/")
    def page_home():
        view = repo.get_home_view(g.db)
        return render_template("index.html", **view, page_title=None, page_description=(
            "ОКТАГОН — актуальная база бойцов UFC: рейтинги, чемпионы, карды событий и подробные профили. "
            "Данные с официального сайта UFC.com."
        ))

    @app.get("/fighters")
    def page_fighters():
        view = repo.query_fighters(g.db, request.args)
        return render_template(
            "fighters.html",
            **view,
            page_title="Бойцы",
            page_description="Каталог всех бойцов UFC с поиском и фильтрами по дивизионам и рейтингам.",
        )

    @app.get("/fighters/<slug>")
    def page_fighter(slug: str):
        slug = slug.strip().lower()
        row = g.db.execute("SELECT detail_synced_at FROM athletes WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            # Бойца нет в каталоге — пробуем загрузить напрямую с официального сайта.
            try:
                sync_service.refresh_fighter(slug, g.db)
            except ufc_source.SourceNotFound:
                abort(404)
            except Exception:  # noqa: BLE001
                abort(404)
        else:
            repo.ensure_fighter_fresh(g.db, slug)

        detail = repo.get_fighter_detail_view(g.db, slug)
        if detail is None:
            abort(404)
        return render_template(
            "fighter.html",
            fighter=detail,
            page_title=detail["name"],
            page_description=(
                f"{detail['name']} — профиль бойца UFC: рекорд {detail['record_display']}, "
                f"{detail['division_ru']}, статистика и история боёв."
            ),
        )

    @app.get("/rankings")
    def page_rankings():
        view = repo.get_rankings_view(g.db)
        return render_template(
            "rankings.html",
            **view,
            page_title="Рейтинги",
            page_description="Официальные рейтинги UFC: pound-for-pound и все весовые дивизионы.",
        )

    @app.get("/events")
    def page_events():
        view = repo.get_events_view(g.db)
        return render_template(
            "events.html",
            **view,
            page_title="События",
            page_description="Календарь событий UFC: ближайшие турниры и последние прошедшие события.",
        )

    @app.get("/events/<slug>")
    def page_event(slug: str):
        slug = slug.strip().lower()
        row = g.db.execute("SELECT card_synced_at FROM events WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            try:
                sync_service.refresh_event(slug, g.db)
            except ufc_source.SourceNotFound:
                abort(404)
            except Exception:  # noqa: BLE001
                abort(404)
        else:
            repo.ensure_event_fresh(g.db, slug)

        event = repo.get_event_detail_view(g.db, slug)
        if event is None:
            abort(404)
        others = [
            repo.event_view_from_row(r)
            for r in g.db.execute(
                "SELECT * FROM events WHERE slug != ? ORDER BY status = 'past', COALESCE(date_ts, 0) "
                "LIMIT 6",
                (slug,),
            ).fetchall()
        ]
        return render_template(
            "event.html",
            event=event,
            other_events=others,
            page_title=event["name"],
            page_description=(
                f"{event['name']} — кард турнира UFC, дата, место проведения и результаты боёв."
            ),
        )

    # ------------------------------------------------------------------
    # JSON API
    # ------------------------------------------------------------------

    def json_response(payload: Any, status: int = 200):
        response = app.response_class(
            json.dumps(payload, ensure_ascii=False, indent=None),
            status=status,
            mimetype="application/json; charset=utf-8",
        )
        return response

    @app.get("/api/meta")
    def api_meta():
        meta = repo.get_common_meta(g.db)
        counts = {
            "athletes": g.db.execute("SELECT COUNT(*) AS c FROM athletes").fetchone()["c"],
            "detailed": g.db.execute(
                "SELECT COUNT(*) AS c FROM athletes WHERE detail_synced_at IS NOT NULL"
            ).fetchone()["c"],
            "rankings": g.db.execute("SELECT COUNT(*) AS c FROM rankings").fetchone()["c"],
            "events": g.db.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"],
            "fights": g.db.execute("SELECT COUNT(*) AS c FROM fighter_fights").fetchone()["c"],
        }
        return json_response({"meta": meta, "counts": counts, "version": APP_VERSION})

    @app.get("/api/search")
    def api_search():
        q = (request.args.get("q") or "").strip()[:80]
        limit = 8
        try:
            limit = min(max(1, int(request.args.get("limit") or 8)), 20)
        except ValueError:
            limit = 8
        if len(q) < 2:
            return json_response({"query": q, "count": 0, "items": []})
        views, _ = repo.load_athlete_views(g.db)
        items = [repo.fighter_search_payload(view) for view in repo.search_fighters(views, q, limit=limit)]
        return json_response({"query": q, "count": len(items), "items": items})

    @app.get("/api/fighters")
    def api_fighters():
        view = repo.query_fighters(g.db, request.args)
        return json_response(
            {
                "total": view["total"],
                "page": view["page"],
                "pages": view["pages"],
                "per_page": view["per_page"],
                "q": view["q"],
                "division": view["division"],
                "status": view["status"],
                "sort": view["sort"],
                "items": [_fighter_public(item) for item in view["items"]],
            }
        )

    @app.get("/api/fighters/<slug>")
    def api_fighter(slug: str):
        slug = slug.strip().lower()
        if g.db.execute("SELECT 1 FROM athletes WHERE slug = ?", (slug,)).fetchone() is None:
            try:
                sync_service.refresh_fighter(slug, g.db)
            except Exception:  # noqa: BLE001
                return json_response({"error": "not_found", "slug": slug}, 404)
        repo.ensure_fighter_fresh(g.db, slug)
        detail = repo.get_fighter_detail_view(g.db, slug)
        if detail is None:
            return json_response({"error": "not_found", "slug": slug}, 404)
        payload = _fighter_public(detail)
        payload.update(
            {
                "record_raw": detail.get("record_raw"),
                "hero_photo": detail.get("hero_photo"),
                "bio": detail.get("bio_items"),
                "stats": detail.get("stats_view"),
                "fights": detail.get("fights"),
                "next_fight": detail.get("next_fight"),
                "hero_summary": detail.get("hero_summary"),
                "has_details": detail.get("has_details"),
                "detail_synced_at": detail.get("detail_synced_at"),
            }
        )
        return json_response(payload)

    @app.get("/api/rankings")
    def api_rankings():
        view = repo.get_rankings_view(g.db)
        groups = []
        for group in view["all"]:
            champion = group.get("champion")
            rows = []
            for row in group["rows"]:
                rows.append(
                    {
                        "rank": row["rank"],
                        "slug": row["slug"],
                        "name": row["name"],
                        "url": row["url"],
                        "photo": row["photo"],
                        "record": row["record"],
                        "change_label": row["change_label"],
                        "change_delta": row["change_delta"],
                    }
                )
            groups.append(
                {
                    "slug": group["slug"],
                    "name": group["name"],
                    "ru": group["ru"],
                    "short": group["short"],
                    "category": group["category"],
                    "gender": group["gender"],
                    "weight_class": group["weight_class"],
                    "champion": (
                        {
                            "slug": champion["slug"],
                            "name": champion["name"],
                            "url": champion["url"],
                            "photo": champion["photo"],
                            "record": champion["record"],
                        }
                        if champion
                        else None
                    ),
                    "rows": rows,
                }
            )
        return json_response(
            {"groups": groups, "synced_at": view["synced_at"], "synced_label": view["synced_label"]}
        )

    @app.get("/api/events")
    def api_events():
        view = repo.get_events_view(g.db)
        return json_response(
            {
                "upcoming": [_event_public(e) for e in view["upcoming"]],
                "past": [_event_public(e) for e in view["past"]],
                "synced_at": view["synced_at"],
                "synced_label": view["synced_label"],
            }
        )

    @app.get("/api/events/<slug>")
    def api_event(slug: str):
        slug = slug.strip().lower()
        if g.db.execute("SELECT 1 FROM events WHERE slug = ?", (slug,)).fetchone() is None:
            return json_response({"error": "not_found", "slug": slug}, 404)
        repo.ensure_event_fresh(g.db, slug)
        event = repo.get_event_detail_view(g.db, slug)
        if event is None:
            return json_response({"error": "not_found", "slug": slug}, 404)
        payload = _event_public(event)
        payload["segments"] = event.get("segments")
        payload["fight_groups"] = [
            {
                "key": group["key"],
                "title": group["title"],
                "fights": [_fight_public(f) for f in group["fights"]],
            }
            for group in event["fight_groups"]
        ]
        payload["card_synced_at"] = event.get("card_synced_at")
        return json_response(payload)

    @app.get("/healthz")
    def healthz():
        try:
            count = g.db.execute("SELECT COUNT(*) AS c FROM athletes").fetchone()["c"]
        except Exception as exc:  # noqa: BLE001
            return json_response({"status": "error", "error": str(exc)}, 503)
        return json_response({"status": "ok", "athletes": count, "version": APP_VERSION})

    # ------------------------------------------------------------------
    # Ошибки
    # ------------------------------------------------------------------

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return json_response({"error": "not_found", "path": request.path}, 404)
        return (
            render_template(
                "404.html",
                page_title="Страница не найдена",
                page_description="Запрошенная страница не найдена.",
            ),
            404,
        )

    @app.errorhandler(500)
    def server_error(error):
        if request.path.startswith("/api/"):
            return json_response({"error": "internal_error"}, 500)
        return (
            render_template(
                "404.html",
                page_title="Ошибка сервера",
                not_found_code="500",
                not_found_title="Что-то пошло не так",
                not_found_text="На сервере произошла ошибка. Попробуйте обновить страницу чуть позже.",
                page_description="Ошибка сервера.",
            ),
            500,
        )

    return app
