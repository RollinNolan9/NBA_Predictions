"""No-money test of the model against live betting lines.

Usage:
  python live_test.py snapshot DATA_DIR LOG_DIR   after rebuilding the notebook, before tip-off
  python live_test.py report LOG_DIR              score every snapshot saved so far

A snapshot saves the model's prediction, the injury list and the current line for
each of today's games that has not started, all from the same few minutes.

The question is whether the line then moves toward the model. That shows an edge
much sooner than wins and losses do. The rules were fixed before the test began:
- A pick is the first snapshot of a game where the model is MIN_EDGE or more
  points away from the line. Later snapshots of that game don't count.
- It is judged by how far that snapshot's book moved toward the pick by tip-off.
  A missing closing line is not saved, so the next report looks it up again.
- After PICKS_NEEDED picks, an average move of MOVE_NEEDED points covers the
  bookmaker's cut at -110. Less than that means no betting.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from betting_lines import API, ODDS_API, get_json, pick_line
from player_impact import INJURIES_URL

MIN_EDGE = 3
PICKS_NEEDED = 300
MOVE_NEEDED = 0.8   # one point is worth about 3 percentage points of win rate, and -110 costs 2.4
MAX_AGE = timedelta(minutes=30)


def snapshot(data_dir, log_dir):
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    events = get_json(f"{API}scoreboard?dates={today:%Y%m%d}")["events"]
    waiting = [e for e in events if e["status"]["type"]["state"] == "pre"
               and datetime.fromisoformat(e["date"].replace("Z", "+00:00")) > now]
    if not waiting:
        print("No games left to start today, so nothing was saved.")
        return

    path = Path(data_dir) / "NBA Predictions Today.csv"
    predicted_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    predictions = pd.read_csv(path)
    if now - predicted_at > MAX_AGE or set(predictions["date"]) != {str(today)}:
        raise SystemExit(f"{path} is out of date. Rebuild the notebook first.")
    margins = predictions.set_index(["home_team", "away_team"])["margin"]

    rows = []
    for event in waiting:
        side = {c["homeAway"]: c["team"]["displayName"] for c in event["competitions"][0]["competitors"]}
        teams = (side["home"], side["away"])
        line = pick_line(get_json(f"{API}summary?event={event['id']}").get("pickcenter") or [])
        if teams not in margins.index or line is None:
            print(f"Skipped {teams[1]} at {teams[0]}: no {'line' if line is None else 'prediction'}")
            continue
        rows.append({
            "taken_at": f"{now:%Y-%m-%dT%H:%M:%SZ}", "predicted_at": f"{predicted_at:%Y-%m-%dT%H:%M:%SZ}",
            "game_id": int(event["id"]), "tipoff": event["date"],
            "home_team": teams[0], "away_team": teams[1],
            "model": round(margins[teams], 2), "line": -line["spread"],
            "book": line["provider"]["name"],
            "home_price": line["homeTeamOdds"].get("spreadOdds"),
            "away_price": line["awayTeamOdds"].get("spreadOdds")})

    injuries = [{"team": team["displayName"], "player": i["athlete"]["displayName"],
                 "status": i["status"], "updated": i["date"]}
                for team in get_json(INJURIES_URL)["injuries"] for i in team["injuries"]]
    log = Path(log_dir)
    log.mkdir(parents=True, exist_ok=True)
    stamp = f"{now:%Y-%m-%dT%H%M%SZ}"
    # one new file per snapshot, so nothing saved earlier can be overwritten
    (log / f"injuries {stamp}.json").write_text(json.dumps(injuries, indent=1))
    games = pd.DataFrame(rows)
    games.to_csv(log / f"snapshot {stamp}.csv", index=False)
    print(f"Saved {len(games)} of {len(waiting)} games")
    if len(games):
        print(games.assign(edge=games["model"] - games["line"])[
            ["away_team", "home_team", "model", "line", "edge"]].round(1).to_string(index=False))


def closing_line(game_id, book):
    """The book's closing line as an expected home margin, or None."""
    for item in get_json(ODDS_API.format(game_id)).get("items") or []:
        if (item.get("provider") or {}).get("name") == book:
            odds = item.get("homeTeamOdds") or {}
            spread = ((odds.get("close") or {}).get("pointSpread") or {}).get("american")
            try:
                return -float(spread)
            except (TypeError, ValueError):
                return None
    return None


def score_games(games, log_dir):
    """Add each snapshot's closing line and the final margin.

    Lookup is per game and book. A missing close is not written, so the next
    report tries again instead of keeping an empty value forever.
    """
    path = Path(log_dir) / "results.csv"
    cols = ["game_id", "book", "close", "actual"]
    known = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=cols)
    if "book" not in known.columns:
        known = pd.DataFrame(columns=cols)
    known = known.dropna(subset=["close", "book"])
    have = {(int(g), b) for g, b in known[["game_id", "book"]].itertuples(index=False)}
    new = []
    for game_id, book in games[["game_id", "book"]].drop_duplicates().itertuples(index=False):
        key = (int(game_id), book)
        if key in have:
            continue
        header = get_json(f"{API}summary?event={game_id}")["header"]["competitions"][0]
        if not header["status"]["type"]["completed"]:
            continue
        close = closing_line(game_id, book)
        if close is None:
            continue
        score = {c["homeAway"]: int(c["score"]) for c in header["competitors"]}
        new.append({"game_id": int(game_id), "book": book, "close": close,
                    "actual": score["home"] - score["away"]})
        have.add(key)
    if new:
        known = pd.concat([known, pd.DataFrame(new)], ignore_index=True) if len(known) else pd.DataFrame(new)
        known.to_csv(path, index=False)
    return games.merge(known, on=["game_id", "book"])


def take_picks(scored, min_edge=0):
    """First snapshot of each game, optionally only those min_edge from the line."""
    rows = scored if not min_edge else scored[(scored["model"] - scored["line"]).abs() >= min_edge]
    return rows.drop_duplicates("game_id")


def line_moves(picks):
    """How far the closing line moved toward the pick, in points of home margin."""
    side = (picks["model"] > picks["line"]).map({True: 1, False: -1})
    return (side * (picks["close"] - picks["line"])).dropna()


def against_spread(picks):
    """True/False per decided game; pushes (actual == line) are left out."""
    decided = picks[picks["actual"] != picks["line"]]
    return (decided["model"] > decided["line"]) == (decided["actual"] > decided["line"])


def describe(name, picks):
    move = line_moves(picks)
    won = against_spread(picks)
    print(f"\n{name}: {len(picks)}")
    if len(move) > 1:
        margin = 1.96 * move.std() / len(move) ** 0.5
        print(f"  Line moved toward the pick by {move.mean():+.2f} points on average "
              f"(95% range {move.mean() - margin:+.2f} to {move.mean() + margin:+.2f}, {len(move)} with a closing line)")
        print(f"  Moved toward {(move > 0).mean():.0%}, away {(move < 0).mean():.0%}, no change {(move == 0).mean():.0%}")
    if len(won):
        print(f"  Against the spread: {won.sum()}-{(~won).sum()} ({won.mean():.1%})")


def report(log_dir):
    files = sorted(Path(log_dir).glob("snapshot *.csv"))
    frames = [f for f in map(pd.read_csv, files) if len(f)]
    if not frames:
        print("No snapshots yet.")
        return
    log = pd.concat(frames).sort_values("taken_at")
    scored = score_games(log, log_dir)
    print(f"{len(files)} snapshots, {log['game_id'].nunique()} games, {scored['game_id'].nunique()} finished")
    if scored.empty:
        return
    picks = take_picks(scored, MIN_EDGE)
    describe(f"Picks {MIN_EDGE}+ points from the line", picks)
    describe("Every game, first snapshot", take_picks(scored))
    print(f"\n{len(picks)} of {PICKS_NEEDED} picks. To bet, the average move must reach {MOVE_NEEDED} points.")


if __name__ == "__main__":
    {"snapshot": snapshot, "report": report}[sys.argv[1]](*sys.argv[2:])
