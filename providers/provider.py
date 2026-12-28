"""Публичный источник расписания и результатов ESPN.

Важно:
- ESPN Scoreboard принимает отдельную календарную дату YYYYMMDD.
- Диапазон YYYYMMDD-YYYYMMDD для этого endpoint может возвращать HTTP 400.
- Коэффициенты и вероятности здесь намеренно не генерируются.
"""
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LEAGUES = [
    ("football", "soccer", "eng.1"),
    ("football", "soccer", "esp.1"),
    ("football", "soccer", "ger.1"),
    ("football", "soccer", "ita.1"),
    ("football", "soccer", "fra.1"),
    ("hockey", "hockey", "nhl"),
    ("basketball", "basketball", "nba"),
]
BASE_URL = "https://site.api.espn.com/apis/site/v2/sports"


def fetch_scoreboard(sport_path, league, date_from, date_to=None):
    """Получает один календарный день. date_to оставлен для совместимости."""
    day = date_from.strftime("%Y%m%d")
    query = urlencode({"dates": day, "limit": 500})
    url = f"{BASE_URL}/{sport_path}/{league}/scoreboard?{query}"
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; SportPredictAI/1.0)",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("events", []), list):
            print(f"Некорректный ответ ESPN ({league}, {day})")
            return {}
        return payload
    except HTTPError as error:
        detail = error.read(300).decode("utf-8", errors="replace")
        print(f"ESPN HTTP {error.code} ({league}, {day}): {detail}")
    except (URLError, TimeoutError, json.JSONDecodeError, OSError) as error:
        print(f"ESPN недоступен ({league}, {day}): {error}")
    return {}


def normalize_event(raw, sport, league):
    competitions = raw.get("competitions", [])
    if not competitions:
        return None
    competition = competitions[0]
    competitors = competition.get("competitors", [])
    home = next((x for x in competitors if x.get("homeAway") == "home"), None)
    away = next((x for x in competitors if x.get("homeAway") == "away"), None)
    if not home or not away:
        return None

    status_data = raw.get("status", {}).get("type", {})
    state = status_data.get("state", "")
    if status_data.get("completed") or state == "post":
        status = "finished"
    elif state == "in":
        status = "in_progress"
    else:
        status = "scheduled"

    return {
        "id": str(raw.get("id", "")),
        "sport": sport,
        "competition": raw.get("season", {}).get("name") or league.upper(),
        "home": home.get("team", {}).get("displayName", ""),
        "away": away.get("team", {}).get("displayName", ""),
        "start_time": raw.get("date"),
        "status": status,
        "home_score": home.get("score"),
        "away_score": away.get("score"),
        "final_outcome": None,
        "markets": [],
    }


def collect_events(date_from, date_to):
    """Запрашивает каждый день отдельно, не используя проблемный диапазон дат."""
    first = date_from.date()
    last = date_to.date()
    days = []
    current = first
    while current <= last:
        days.append(datetime.combine(current, datetime.min.time(), tzinfo=timezone.utc))
        current += timedelta(days=1)

    tasks = [
        (sport, sport_path, league, day)
        for sport, sport_path, league in LEAGUES
        for day in days
    ]
    result = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(fetch_scoreboard, sport_path, league, day): (sport, league)
            for sport, sport_path, league, day in tasks
        }
        for future in as_completed(futures):
            sport, league = futures[future]
            data = future.result()
            for raw in data.get("events", []):
                event = normalize_event(raw, sport, league)
                if event and event["id"] and event["start_time"]:
                    result.append(event)

    # Убираем дубликаты, сохраняя один экземпляр каждого ESPN event ID.
    unique = {event["id"]: event for event in result}
    return sorted(unique.values(), key=lambda event: event["start_time"] or "")


def get_upcoming_events():
    """Возвращает только запланированные события строго в следующие 24 часа."""
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(hours=24)
    events = collect_events(now, deadline)
    upcoming = []
    for event in events:
        if event.get("status") != "scheduled":
            continue
        try:
            start = datetime.fromisoformat(
                str(event.get("start_time", "")).replace("Z", "+00:00")
            )
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            start = start.astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if now <= start <= deadline:
            upcoming.append(event)
    return upcoming


def get_event_updates(event_ids):
    wanted = {str(event_id) for event_id in event_ids}
    if not wanted:
        return []
    now = datetime.now(timezone.utc)
    events = collect_events(now - timedelta(days=3), now + timedelta(days=1))
    return [event for event in events if event["id"] in wanted]
