"""Checks the no-money test's locked-in scoring rules. No ESPN calls."""
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

import live_test


def snapshot_row(game_id, taken_at, model, line, book="DraftKings"):
    return {
        "taken_at": taken_at, "predicted_at": taken_at, "game_id": game_id,
        "tipoff": "2026-12-23T00:00Z", "home_team": "A", "away_team": "B",
        "model": model, "line": line, "book": book,
        "home_price": -110, "away_price": -110,
    }


def write_snapshots(log_dir, rows_by_file):
    for name, rows in rows_by_file:
        pd.DataFrame(rows).to_csv(Path(log_dir) / name, index=False)


def summary(completed, home=110, away=100):
    return {"header": {"competitions": [{
        "status": {"type": {"completed": completed}},
        "competitors": [
            {"homeAway": "home", "score": str(home)},
            {"homeAway": "away", "score": str(away)},
        ],
    }]}}


class FakeEspn:
    """URL -> JSON. odds[game_id][book] is expected home margin, or None."""

    def __init__(self, finished=(), odds_by_game=None):
        self.finished = {int(g): scores for g, scores in dict(finished).items()}
        self.odds_by_game = odds_by_game or {}
        self.odds_calls = 0

    def __call__(self, url):
        if "odds" in url:
            self.odds_calls += 1
            game_id = int(url.split("/events/")[1].split("/")[0])
            return {"items": [
                {"provider": {"name": book},
                 "homeTeamOdds": {} if close is None else {
                     "close": {"pointSpread": {"american": str(-close)}}}}
                for book, close in self.odds_by_game.get(game_id, {}).items()
            ]}
        if "summary" in url:
            game_id = int(url.rsplit("=", 1)[1])
            if game_id not in self.finished:
                return summary(False)
            home, away = self.finished[game_id]
            return summary(True, home, away)
        raise AssertionError(url)


class PickRules(unittest.TestCase):
    def test_pick_is_first_snapshot_three_from_the_line(self):
        scored = pd.DataFrame([
            snapshot_row(1, "2026-12-21T00:00:00Z", 4, 3.5),
            snapshot_row(1, "2026-12-21T01:00:00Z", 8, 3.5),
            snapshot_row(1, "2026-12-21T02:00:00Z", 9, 3.5),
        ])
        pick = live_test.take_picks(scored, live_test.MIN_EDGE)
        self.assertEqual(list(pick["taken_at"]), ["2026-12-21T01:00:00Z"])
        self.assertEqual(list(pick["model"]), [8])

    def test_line_move_sign_for_home_and_away_picks(self):
        picks = pd.DataFrame([
            {**snapshot_row(1, "t", 8, 5), "close": 7},    # home pick, close toward home: +2
            {**snapshot_row(2, "t", 1, 5), "close": 3},    # away pick, close toward away: +2
            {**snapshot_row(3, "t", 8, 5), "close": 4},    # home pick, close away: -1
        ])
        self.assertEqual(list(live_test.line_moves(picks)), [2.0, 2.0, -1.0])

    def test_pushes_are_not_against_the_spread(self):
        picks = pd.DataFrame([
            {**snapshot_row(1, "t", 8, 5), "actual": 10},  # home pick, home covers
            {**snapshot_row(2, "t", 8, 5), "actual": 5},   # push
            {**snapshot_row(3, "t", 8, 5), "actual": 4},   # home pick, home misses
        ])
        won = live_test.against_spread(picks)
        self.assertEqual(list(won), [True, False])


class ScoreGames(unittest.TestCase):
    def score(self, log_dir, espn):
        log = pd.concat(map(pd.read_csv, sorted(Path(log_dir).glob("snapshot *.csv")))).sort_values("taken_at")
        with patch.object(live_test, "get_json", side_effect=espn):
            return live_test.score_games(log, log_dir)

    def test_missing_close_is_not_saved_and_is_looked_up_again(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [("snapshot 1.csv", [snapshot_row(7, "t", 8, 5)])])
            espn = FakeEspn(finished={7: (110, 100)}, odds_by_game={7: {"DraftKings": None}})
            first = self.score(log_dir, espn)
            self.assertTrue(first.empty)
            self.assertFalse((Path(log_dir) / "results.csv").exists())
            espn.odds_by_game[7]["DraftKings"] = 6.5
            second = self.score(log_dir, espn)
            self.assertEqual(list(second["close"]), [6.5])
            self.assertEqual(list(second["actual"]), [10])
            self.assertGreaterEqual(espn.odds_calls, 2)

    def test_pick_uses_that_snapshot_book_close(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [
                ("snapshot 1.csv", [snapshot_row(7, "2026-12-21T00:00:00Z", 6, 5, "ESPN BET")]),
                ("snapshot 2.csv", [snapshot_row(7, "2026-12-21T01:00:00Z", 9, 5, "DraftKings")]),
            ])
            espn = FakeEspn(
                finished={7: (112, 100)},
                odds_by_game={7: {"ESPN BET": 5.0, "DraftKings": 8.0}},
            )
            scored = self.score(log_dir, espn)
            pick = live_test.take_picks(scored, live_test.MIN_EDGE)
            self.assertEqual(list(pick["book"]), ["DraftKings"])
            self.assertEqual(list(pick["close"]), [8.0])
            first = live_test.take_picks(scored)
            self.assertEqual(list(first["book"]), ["ESPN BET"])
            self.assertEqual(list(first["close"]), [5.0])

    def test_saved_null_close_is_looked_up_again(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [("snapshot 1.csv", [snapshot_row(7, "t", 8, 5)])])
            pd.DataFrame([{"game_id": 7, "book": "DraftKings", "close": float("nan"), "actual": 10}]).to_csv(
                Path(log_dir) / "results.csv", index=False)
            espn = FakeEspn(finished={7: (110, 100)}, odds_by_game={7: {"DraftKings": 6.5}})
            scored = self.score(log_dir, espn)
            self.assertEqual(list(scored["close"]), [6.5])

    def test_old_results_with_empty_close_are_looked_up_again(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [("snapshot 1.csv", [snapshot_row(7, "t", 8, 5)])])
            pd.DataFrame([{"game_id": 7, "close": float("nan"), "actual": 10}]).to_csv(
                Path(log_dir) / "results.csv", index=False)
            espn = FakeEspn(finished={7: (110, 100)}, odds_by_game={7: {"DraftKings": 6.5}})
            scored = self.score(log_dir, espn)
            self.assertEqual(list(scored["close"]), [6.5])

    def test_unfinished_games_are_not_cached(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [("snapshot 1.csv", [snapshot_row(7, "t", 8, 5)])])
            espn = FakeEspn(finished={}, odds_by_game={7: {"DraftKings": 6.0}})
            self.assertTrue(self.score(log_dir, espn).empty)
            self.assertFalse((Path(log_dir) / "results.csv").exists())


class Report(unittest.TestCase):
    def test_empty_snapshot_file_is_skipped(self):
        with TemporaryDirectory() as log_dir:
            (Path(log_dir) / "snapshot empty.csv").write_text("taken_at,game_id,model,line,book\n")
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                live_test.report(log_dir)
            self.assertIn("No snapshots yet", buf.getvalue())

    def test_report_counts_the_three_point_pick(self):
        with TemporaryDirectory() as log_dir:
            write_snapshots(log_dir, [
                ("snapshot 1.csv", [snapshot_row(7, "2026-12-21T00:00:00Z", 6, 5)]),
                ("snapshot 2.csv", [snapshot_row(7, "2026-12-21T01:00:00Z", 9, 5)]),
            ])
            espn = FakeEspn(finished={7: (120, 100)}, odds_by_game={7: {"DraftKings": 7.0}})
            buf = io.StringIO()
            with patch.object(live_test, "get_json", side_effect=espn), patch("sys.stdout", buf):
                live_test.report(log_dir)
            out = buf.getvalue()
            self.assertIn("1 of 300 picks", out)
            self.assertIn("Picks 3+ points from the line: 1", out)


if __name__ == "__main__":
    unittest.main()
