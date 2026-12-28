"""API-Football (API-Sports) adapter.

Requires API_FOOTBALL_KEY. No probabilities are fabricated: odds are ingested
with probability=None until an independently validated model is connected.
"""
from __future__ import annotations

import os
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE_URL = "https://v3.football.api-sports.io"


def _request(endpoint: str, params: dict) -> dict:
    key = os.getenv("API_FOOTBALL_KEY", "").strip()
    if not key:
        raise RuntimeError("API_FOOTBALL_KEY is not configured")
    url = f"{BASE_URL}/{endpoint}?{urlencode(params)}"
    req = Request(url, headers={"x-apisports-key": key, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=25) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read(300).decode("utf-8", errors="replace")
        raise RuntimeError(f"API-Football HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(f"API-Football request failed: {exc}") from exc
    errors = payload.get("errors")
    if errors:
        raise RuntimeError(f"API-Football returned errors: {errors}")
    return payload


def _status(fixture: dict) -> str:
    short = fixture.get("status", {}).get("short", "")
    if short in {"FT", "AET", "PEN"}:
        return "finished"
    if short in {"PST", "CANC", "ABD", "AWD", "WO"}:
        return "postponed"
    if short in {"1H", "HT", "2H", "ET", "BT", "P", "LIVE"}:
        return "in_progress"
    return "scheduled"


def _event(item: dict) -> dict | None:
    fixture = item.get("fixture", {})
    teams = item.get("teams", {})
    home = teams.get("home", {})
    away = teams.get("away", {})
    if not fixture.get("id") or not fixture.get("date") or not home.get("name") or not away.get("name"):
        return None
    goals = item.get("goals", {})
    return {
        "id": str(fixture["id"]),
        "sport": "football",
        "competition": item.get("league", {}).get("name", ""),
        "league_id": item.get("league", {}).get("id"),
        "home_team_id": home.get("id"),
        "away_team_id": away.get("id"),
        "home": home["name"],
        "away": away["name"],
        "start_time": fixture["date"],
        "status": _status(fixture),
        "home_score": goals.get("home"),
        "away_score": goals.get("away"),
        "final_outcome": None,
        "markets": [],
    }


def _attach_odds(events: list[dict], odds_payload: dict) -> None:
    by_id = {event["id"]: event for event in events}
    for item in odds_payload.get("response", []):
        fixture_id = str(item.get("fixture", {}).get("id", ""))
        event = by_id.get(fixture_id)
        if not event:
            continue
        for bookmaker in item.get("bookmakers", []):
            bookmaker_name = bookmaker.get("name", "Unknown bookmaker")
            for bet in bookmaker.get("bets", []):
                market_name = bet.get("name", "Market")
                for selection in bet.get("values", []):
                    raw_odd = selection.get("odd")
                    try:
                        odd = float(raw_odd)
                    except (TypeError, ValueError):
                        continue
                    if odd <= 1:
                        continue
                    selection_name = selection.get("value", "")
                    event["markets"].append({
                        "name": f"{market_name}: {selection_name}",
                        "odds": odd,
                        "probability": None,
                        "bookmaker": bookmaker_name,
                        "reason": "Коэффициент получен из API-Football; вероятность модели ещё не рассчитана.",
                    })


def _dates(start: datetime, end: datetime):
    day = start.date()
    while day <= end.date():
        yield day.isoformat()
        day += timedelta(days=1)


def get_upcoming_events() -> list[dict]:
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(hours=24)
    events_by_id: dict[str, dict] = {}
    for day in _dates(now, deadline):
        fixtures = _request("fixtures", {"date": day})
        day_events = [e for raw in fixtures.get("response", []) if (e := _event(raw))]
        odds = _request("odds", {"date": day})
        _attach_odds(day_events, odds)
        for event in day_events:
            try:
                start = datetime.fromisoformat(event["start_time"].replace("Z", "+00:00"))
            except ValueError:
                continue
            if start.tzinfo and now <= start.astimezone(timezone.utc) <= deadline and event["status"] == "scheduled":
                events_by_id[event["id"]] = event
    return sorted(events_by_id.values(), key=lambda e: e["start_time"])


def get_event_updates(event_ids: list[str]) -> list[dict]:
    wanted = {str(value) for value in event_ids}
    if not wanted:
        return []
    now = datetime.now(timezone.utc)
    events = []
    for day in _dates(now - timedelta(days=3), now):
        payload = _request("fixtures", {"date": day})
        for raw in payload.get("response", []):
            event = _event(raw)
            if event and event["id"] in wanted:
                events.append(event)
    return events


def get_league_season_fixtures(league_id: int, season: int) -> list[dict]:
    """Download completed fixtures for one league-season (one API request)."""
    payload = _request("fixtures", {"league": league_id, "season": season})
    output = []
    for raw in payload.get("response", []):
        event = _event(raw)
        if not event or event.get("status") != "finished":
            continue
        if event.get("home_score") is None or event.get("away_score") is None:
            continue
        output.append(event)
    return output
