"""Публичный источник расписания и результатов ESPN.
Коэффициенты и вероятности здесь намеренно не генерируются.
"""

import json
from datetime import datetime, timedelta, timezone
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


def fetch_scoreboard(sport_path, league, date_from, date_to):
    dates = f"{date_from:%Y%m%d}-{date_to:%Y%m%d}"
    query = urlencode({"dates": dates, "limit": 500})
    url = f"{BASE_URL}/{sport_path}/{league}/scoreboard?{query}"

    request = Request(
        url,
        headers={"User-Agent": "SportPredictAI/1.0"}
    )

    try:
        with urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as error:
        print(f"Источник недоступен ({league}): {error}")
        return {}


def normalize_event(raw, sport, league):
    competitions = raw.get("competitions", [])
    if not competitions:
        return None

    competition = competitions[0]
    competitors = competition.get("competitors", [])

    home = next(
        (x for x in competitors if x.get("homeAway") == "home"),
        None
    )
    away = next(
        (x for x in competitors if x.get("homeAway") == "away"),
        None
    )

    if not home or not away:
        return None

    status_data = raw.get("status", {}).get("type", {})
    completed = status_data.get("completed", False)
    state = status_data.get("state", "")

    if completed:
        status = "finished"
    elif state == "in":
        status = "in_progress"
    else:
        status = "scheduled"

    return {
        "id": str(raw.get("id", "")),
        "sport": sport,
        "competition": raw.get("season", {}).get("name")
                      or league.upper(),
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
    result = []

    for sport, sport_path, league in LEAGUES:
        data = fetch_scoreboard(
            sport_path, league, date_from, date_to
        )

        for raw in data.get("events", []):
            event = normalize_event(raw, sport, league)
            if event and event["id"] and event["start_time"]:
                result.append(event)

    return result


def get_upcoming_events():
    now = datetime.now(timezone.utc)

    events = collect_events(
        now,
        now + timedelta(days=7)
    )

    return [
        event for event in events
        if event["status"] == "scheduled"
    ]


def get_event_updates(event_ids):
    wanted = {str(event_id) for event_id in event_ids}

    if not wanted:
        return []

    now = datetime.now(timezone.utc)

    events = collect_events(
        now - timedelta(days=3),
        now + timedelta(days=1)
    )

    return [
        event for event in events
        if event["id"] in wanted
    ]
