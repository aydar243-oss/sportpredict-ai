from __future__ import annotations
import json
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone
from dateutil.parser import isoparse
from providers.provider import get_upcoming_events as get_espn_upcoming, get_event_updates as get_espn_updates
from providers.api_football import get_upcoming_events as get_api_football_upcoming, get_event_updates as get_api_football_updates

def get_upcoming_events():
    if os.getenv("API_FOOTBALL_KEY", "").strip():
        try:
            return get_api_football_upcoming()
        except RuntimeError as exc:
            print(f"API-Football недоступен, используем резервный источник ESPN: {exc}")
    return get_espn_upcoming()

def get_event_updates(event_ids):
    if os.getenv("API_FOOTBALL_KEY", "").strip():
        try:
            return get_api_football_updates(event_ids)
        except RuntimeError as exc:
            print(f"API-Football недоступен при проверке результатов, используем ESPN: {exc}")
    return get_espn_updates(event_ids)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE_FILE = DATA / "state.json"
PUBLIC_FILE = DATA / "public.json"
HISTORY_FILE = DATA / "history.json"
WINDOW = timedelta(hours=24)
MIN_ODDS, MAX_ODDS = 1.80, 2.20
VIRTUAL_STAKE = 1000.0

def now_utc():
    return datetime.now(timezone.utc)

def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()

def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default

def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

def settled_result(event):
    status = event.get("status")
    outcome = event.get("final_outcome")
    if status == "postponed":
        return "void"
    if status == "finished" and outcome in {"win", "loss", "void"}:
        return outcome
    return None

def update_existing(history):
    updates = get_event_updates([p["event_id"] for p in history if p.get("result") == "pending"])
    by_id = {e.get("id"): e for e in updates}
    for item in history:
        if item.get("result") != "pending":
            continue
        event = by_id.get(item["event_id"])
        if not event:
            continue
        outcome = settled_result(event)
        if outcome:
            item["result"] = outcome
            item["settled_at"] = iso(now_utc())
    return history

def choose_candidate(events, current_time):
    candidates = []
    for event in events:
        try:
            start = isoparse(event["start_time"])
            if start.tzinfo is None:
                continue
        except (KeyError, ValueError, TypeError):
            continue
        if not (current_time < start <= current_time + WINDOW):
            continue
        if event.get("status") != "scheduled":
            continue
        for market in event.get("markets", []):
            try:
                odds = float(market["odds"])
                probability = float(market["probability"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (MIN_ODDS <= odds <= MAX_ODDS and 0 < probability < 1):
                continue
            # Expected value filter; threshold is deliberately conservative.
            edge = probability * odds - 1
            if edge <= 0:
                continue
            candidates.append((edge, event, market, start))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0]

def stats(history):
    settled = [p for p in history if p.get("result") in {"win", "loss"}]
    wins = sum(p["result"] == "win" for p in settled)
    turnover = len(settled) * VIRTUAL_STAKE
    profit = sum(((float(p["odds"]) - 1) * VIRTUAL_STAKE if p["result"] == "win" else -VIRTUAL_STAKE) for p in settled)
    return {
        "total": len(history),
        "settled": len(settled),
        "wins": wins,
        "losses": sum(p["result"] == "loss" for p in settled),
        "pending": sum(p.get("result") == "pending" for p in history),
        "hit_rate": round(wins / len(settled) * 100, 2) if settled else None,
        "roi": round(profit / turnover * 100, 2) if turnover else None,
        "virtual_stake_rub": VIRTUAL_STAKE,
    }

def main():
    DATA.mkdir(exist_ok=True)
    now = now_utc()
    state = read_json(STATE_FILE, {"last_cycle_at": None, "current_prediction_id": None})
    history = read_json(HISTORY_FILE, [])
    history = update_existing(history)

    # Refresh the public fixture list on every scheduled run, independently
    # from the 24-hour prediction cycle.
    try:
        upcoming_events = get_upcoming_events()
    except Exception as exc:
        print(f"Не удалось обновить список матчей: {exc}")
        upcoming_events = read_json(DATA / "upcoming_events.json", [])

    last_cycle = isoparse(state["last_cycle_at"]) if state.get("last_cycle_at") else None
    should_start = last_cycle is None or now >= last_cycle + WINDOW

    if should_start:
        cycle_id = now.strftime("%Y%m%dT%H%M%SZ")
        chosen = choose_candidate(upcoming_events, now)
        state["last_cycle_at"] = iso(now)
        state["current_prediction_id"] = None
        if chosen:
            edge, event, market, start = chosen
            prediction = {
                "id": cycle_id,
                "event_id": event["id"],
                "created_at": iso(now),
                "cycle_ends_at": iso(now + WINDOW),
                "sport": event.get("sport", "unknown"),
                "competition": event.get("competition", ""),
                "match": f'{event.get("home","")} — {event.get("away","")}',
                "market": market.get("name", ""),
                "odds": round(float(market["odds"]), 2),
                "probability": round(float(market["probability"]) * 100, 1),
                "edge": round(edge, 4),
                "kickoff": iso(start),
                "reason": market.get("reason", ""),
                "result": "pending",
            }
            history.insert(0, prediction)
            state["current_prediction_id"] = cycle_id
            state["cycle_status"] = "published"
        else:
            state["cycle_status"] = "no_bet"
            state["last_no_bet_at"] = iso(now)

    write_json(STATE_FILE, state)
    write_json(HISTORY_FILE, history)
    write_json(DATA / "upcoming_events.json", upcoming_events)
    current = next((p for p in history if p["id"] == state.get("current_prediction_id")), None)
    public = {
        "generated_at": iso(now),
        "cycle": state,
        "current_prediction": current,
        "history": history[:100],
        "upcoming_events": upcoming_events[:50],
        "statistics": stats(history),
        "notice": "Только виртуальные прогнозы. Результаты и коэффициенты зависят от подключённого источника данных.",
    }
    write_json(PUBLIC_FILE, public)
    print(json.dumps({"cycle_status": state.get("cycle_status"), "has_prediction": bool(current), "statistics": public["statistics"]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
