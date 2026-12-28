from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime
import time
from pathlib import Path

from providers.api_football import get_league_season_fixtures

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RAW_FILE = DATA / "historical_fixtures.json"
MODEL_FILE = DATA / "football_model.json"
REPORT_FILE = DATA / "model_report.json"

# API-Football league IDs: England, Spain, Italy, Germany, France, Portugal.
LEAGUES = {
    39: "Premier League",
    140: "La Liga",
    135: "Serie A",
    78: "Bundesliga",
    61: "Ligue 1",
    94: "Primeira Liga",
}
SEASONS = (2022, 2023, 2024)
K = 24.0  # Baseline Elo K-factor; validated in chronological holdout testing.
HOME_ADVANTAGE = 60.0


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch_history() -> list[dict]:
    existing = {}
    if RAW_FILE.exists():
        try:
            existing = json.loads(RAW_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    rows = existing.get("fixtures", [])
    by_id = {str(row["id"]): row for row in rows if row.get("id")}
    fetched = set(existing.get("completed_league_seasons", []))

    for league_id, league_name in LEAGUES.items():
        for season in SEASONS:
            key = f"{league_id}:{season}"
            if key in fetched:
                continue
            try:
                time.sleep(12)
                fixtures = get_league_season_fixtures(league_id, season)
            except RuntimeError as exc:
                print(f"{league_name} {season}: пропуск — {exc}")
                if "rateLimit" in str(exc) or "429" in str(exc):
                    print("Остановлено по лимиту запросов. Повторить позже.")
                    break
                continue
            for event in fixtures:
                event["league_name"] = league_name
                event["season"] = season
                by_id[str(event["id"])] = event
            fetched.add(key)
            result = sorted(by_id.values(), key=lambda row: row["start_time"])
            DATA.mkdir(exist_ok=True)
            RAW_FILE.write_text(
                json.dumps({"completed_league_seasons": sorted(fetched), "fixtures": result},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"{league_name} {season}: {len(fixtures)} завершённых матчей; сохранено всего: {len(result)}")

    return sorted(by_id.values(), key=lambda row: row["start_time"])


def expected_home(rating_home: float, rating_away: float) -> float:
    return 1.0 / (1.0 + 10.0 ** (-(rating_home + HOME_ADVANTAGE - rating_away) / 400.0))


def outcome(home_goals: int, away_goals: int) -> int:
    if home_goals > away_goals:
        return 0
    if home_goals == away_goals:
        return 1
    return 2


def run_backtest(fixtures: list[dict]) -> tuple[dict, dict]:
    fixtures = sorted(fixtures, key=lambda row: row["start_time"])
    seasons = sorted({int(row["season"]) for row in fixtures})
    if len(seasons) < 2:
        raise RuntimeError("Нужно минимум два доступных сезона для честного временного теста")
    test_season = seasons[-1]
    train_rows = [r for r in fixtures if int(r["season"]) < test_season]
    test_rows = [r for r in fixtures if int(r["season"]) == test_season]
    if len(train_rows) < 300 or len(test_rows) < 100:
        raise RuntimeError(
            f"Недостаточно данных: обучение={len(train_rows)}, тест={len(test_rows)}"
        )

    draws = sum(int(r["home_score"]) == int(r["away_score"]) for r in train_rows)
    draw_rate = min(0.34, max(0.18, draws / len(train_rows)))
    ratings = defaultdict(lambda: 1500.0)
    test_predictions = []
    correct = 0
    logloss = 0.0
    brier = 0.0

    for row in fixtures:
        league = str(row.get("league_id") or row.get("league_name") or "unknown")
        home = f"{league}:{row.get('home_team_id') or row['home']}"
        away = f"{league}:{row.get('away_team_id') or row['away']}"
        hg, ag = int(row["home_score"]), int(row["away_score"])
        actual = outcome(hg, ag)
        exp_home = expected_home(ratings[home], ratings[away])
        probs = [(1.0 - draw_rate) * exp_home, draw_rate,
                 (1.0 - draw_rate) * (1.0 - exp_home)]

        if int(row["season"]) == test_season:
            p = max(1e-9, probs[actual])
            logloss -= math.log(p)
            target = [1.0 if i == actual else 0.0 for i in range(3)]
            brier += sum((probs[i] - target[i]) ** 2 for i in range(3))
            pred = max(range(3), key=lambda i: probs[i])
            correct += pred == actual
            test_predictions.append({
                "fixture_id": row["id"], "actual": actual, "probabilities": probs
            })

        # Elo updates occur only after each match, so no future result leaks
        # into its own prediction.
        actual_score = 1.0 if actual == 0 else (0.5 if actual == 1 else 0.0)
        margin = abs(hg - ag)
        multiplier = math.log1p(margin) if margin else 1.0
        change = K * multiplier * (actual_score - exp_home)
        ratings[home] += change
        ratings[away] -= change

    count = len(test_predictions)
    report = {
        "model": "baseline_elo_1x2",
        "training_matches": len(train_rows),
        "test_matches": count,
        "test_season": test_season,
        "draw_rate_from_training": round(draw_rate, 4),
        "accuracy_percent": round(correct / count * 100, 2),
        "log_loss": round(logloss / count, 4),
        "brier_score": round(brier / count, 4),
        "note": "Экспериментальная базовая модель. Не является подтверждением прибыльности; тестовый сезон отделён по времени.",
    }
    model = {
        "model": "baseline_elo_1x2",
        "trained_through": max(r["start_time"] for r in fixtures),
        "draw_rate": draw_rate,
        "home_advantage_elo": HOME_ADVANTAGE,
        "ratings": dict(ratings),
        "leagues": LEAGUES,
    }
    return model, report


def main():
    fixtures = fetch_history()
    model, report = run_backtest(fixtures)
    MODEL_FILE.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("MODEL_BACKTEST", json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
