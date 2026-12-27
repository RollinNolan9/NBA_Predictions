"""Run with: python -m unittest"""
import contextlib
import io
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd

import betting_lines
import live_test
import player_impact

DRAFTKINGS = {"name": "DraftKings"}


def player_games(rows):
    """Player box score from (day, team_id, minutes) rows for one player."""
    return pd.DataFrame([
        {**dict.fromkeys(player_impact.COLUMNS, 0), "game_id": i, "season": 2026, "athlete_id": 7,
         "game_date": day, "game_date_time": day, "team_id": team, "minutes": minutes, "points": minutes}
        for i, (day, team, minutes) in enumerate(rows)])


class AllStarBreak(unittest.TestCase):
    def test_star_hurt_after_the_all_star_game_is_missing(self):
        games = player_games([("2026-02-10", 1, 36), ("2026-02-15", 132374, 20), ("2026-02-19", 1, 0)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "box.csv"
            games.to_csv(path, index=False)
            features = player_impact.absence_features(player_impact.load_player_games(path))
        self.assertEqual(features["missing_minutes"].tolist(), [0, 36])


class ReturningPlayer(unittest.TestCase):
    def test_day_to_day_player_is_in_the_lineup_after_a_long_absence(self):
        star = player_games([(f"2026-01-{day:02d}", 1, 36 if day < 5 else 0) for day in range(1, 21)])
        starter = star.assign(athlete_id=8, minutes=30, points=5)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "box.csv"
            pd.concat([star, starter]).to_csv(path, index=False)
            box = player_impact.load_player_games(path)
        upcoming = [(99, 1, 2026)]
        without = player_impact.absence_features(box, upcoming)["lineup_value"].iloc[-1]
        with_star = player_impact.absence_features(box, upcoming, day_to_day={7})["lineup_value"].iloc[-1]
        self.assertGreater(with_star, without)


class BettingLines(unittest.TestCase):
    def test_one_failed_lookup_keeps_the_rest(self):
        def add_line(game):
            if game["game_id"] == 2:
                raise TimeoutError("no answer")
            return game
        games = {i: {"game_id": i, "date": "2026-01-01", "season": 2026} for i in (1, 2, 3)}
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(betting_lines, "finished_games", return_value=games), \
                mock.patch.object(betting_lines, "add_line", add_line):
            path = Path(folder) / "lines.csv"
            betting_lines.update_lines(2026, path)
            self.assertEqual(pd.read_csv(path)["game_id"].tolist(), [1, 3])


class TeamRecords(unittest.TestCase):
    def test_nba_cup_final_does_not_count(self):
        # season_games lives in the notebook, so its source is read from there
        notebook = (Path(__file__).parent / "NBA Elo Code.qmd").read_text(encoding="utf-8")
        source = re.search(r"def season_games.*?\n\n", notebook, re.S).group()
        games = pd.DataFrame(
            [("2025-12-14", "STD", "Knicks", "Spurs", 90, 100), ("2025-12-16", "CC", "Knicks", "Spurs", 124, 113)],
            columns=["date", "type_abbreviation", "home_display_name", "away_display_name", "home_score", "away_score"])
        scope = {"nba_season_data": games.assign(season=2026, season_type=2), "current_season": 2026}
        exec(source, scope)
        self.assertEqual(scope["season_games"](2)["winner"].tolist(), ["Spurs"])


class LiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.log = Path(folder.name) / "data", Path(folder.name) / "log"
        self.data.mkdir()
        self.log.mkdir()
        self.lines, self.odds = [], []
        patch = mock.patch.object(live_test, "get_json", self.espn)
        patch.start()
        self.addCleanup(patch.stop)

    def espn(self, url):
        if "scoreboard" in url:
            teams = [{"homeAway": "home", "team": {"displayName": "Home"}},
                     {"homeAway": "away", "team": {"displayName": "Away"}}]
            tipoff = datetime.now(timezone.utc) + timedelta(hours=1)
            return {"events": [{"id": "1", "date": tipoff.isoformat(), "status": {"type": {"state": "pre"}},
                                "competitions": [{"competitors": teams}]}]}
        if "summary" in url:
            score = [{"homeAway": "home", "score": "100"}, {"homeAway": "away", "score": "90"}]
            return {"pickcenter": self.lines, "header": {"competitions": [
                {"status": {"type": {"completed": True}}, "competitors": score}]}}
        return {"injuries": []} if "injuries" in url else {"items": self.odds}

    def run_quietly(self, function, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            function(*args)
        return output.getvalue()

    def snapshot(self):
        today = datetime.now(ZoneInfo("America/New_York")).date()
        pd.DataFrame([{"date": today, "home_team": "Home", "away_team": "Away", "margin": 8.0}]).to_csv(
            self.data / "NBA Predictions Today.csv", index=False)
        return self.run_quietly(live_test.snapshot, self.data, self.log)

    def test_snapshot_without_lines_saves_nothing(self):
        self.snapshot()
        self.assertEqual(list(self.log.iterdir()), [])

    def test_report_waits_for_the_closing_line(self):
        (self.log / "snapshot 2026-01-01T000000Z.csv").write_text("\n")  # left by an older version
        self.lines = [{"spread": -2.5, "provider": DRAFTKINGS, "homeTeamOdds": {}, "awayTeamOdds": {}}]
        self.snapshot()
        self.assertIn("Against the spread: 1-0", self.run_quietly(live_test.report, self.log))
        self.assertEqual(len(pd.read_csv(self.log / "results.csv")), 0)
        self.odds = [{"provider": DRAFTKINGS, "homeTeamOdds": {"close": {"pointSpread": {"american": "-5.5"}}}}]
        self.run_quietly(live_test.report, self.log)
        results = pd.read_csv(self.log / "results.csv")
        self.assertEqual(results.to_dict("records"), [{"game_id": 1, "close": 5.5, "actual": 10}])


if __name__ == "__main__":
    unittest.main()
