"""Download the point spread and money line for every NBA game in a season.

Usage: python betting_lines.py SEASON OUTPUT_CSV
SEASON is the year the season ends in, so 2026 means 2025-26.

Games already in OUTPUT_CSV are not looked up again, so a daily run only
fetches new games. OUTPUT_CSV can hold several seasons. Games that ESPN has no
line for are saved with an empty spread. Games whose lookup failed are not saved,
so the next run tries them again.
"""
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
# has lines the first address lacks, including all of 2023-24 and 2024-25
ODDS_API = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{0}/competitions/{0}/odds?limit=50"
COLUMNS = ["game_id", "date", "season", "home_team", "away_team", "home_score",
           "away_score", "provider", "home_spread", "home_moneyline", "away_moneyline"]

# prediction sites that ESPN lists next to the sportsbook lines
NOT_SPORTSBOOKS = {"numberfire", "teamrankings", "accuscore", "betegy"}
PREFERRED = ["ESPN BET", "DraftKings"]


def get_json(url):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def finished_games(season):
    """List finished regular-season, play-in and playoff games."""
    # 2019-20 ran into October 2020
    months = [(season - 1, m) for m in (10, 11, 12)] + [(season, m) for m in range(1, 11)]
    games = {}
    for year, month in months:
        for event in get_json(f"{API}scoreboard?dates={year}{month:02d}&limit=1000")["events"]:
            # season types: 2 regular season, 3 playoffs, 5 play-in
            if (event["season"]["year"] != season or event["season"]["type"] not in (2, 3, 5)
                    or not event["status"]["type"]["completed"]):
                continue
            game = event["competitions"][0]
            if game["type"]["abbreviation"] == "ALLSTAR":
                continue
            side = {c["homeAway"]: c for c in game["competitors"]}
            games[int(event["id"])] = {
                "game_id": int(event["id"]), "date": event["date"], "season": season,
                "home_team": side["home"]["team"]["displayName"],
                "away_team": side["away"]["team"]["displayName"],
                "home_score": int(side["home"]["score"]),
                "away_score": int(side["away"]["score"]),
            }
    return games


def pick_line(lines):
    """The first usable pre-game line, taking the preferred books first."""
    usable = [line for line in lines
              if line.get("spread") is not None
              and line["provider"]["name"].lower() not in NOT_SPORTSBOOKS
              and "live" not in line["provider"]["name"].lower()]
    order = {book: i for i, book in enumerate(PREFERRED)}
    return min(usable, key=lambda line: order.get(line["provider"]["name"], len(order)), default=None)


def add_line(game):
    """Return the game with its line, or without one when ESPN has no spread for it."""
    line = (pick_line(get_json(f"{API}summary?event={game['game_id']}").get("pickcenter") or [])
            or pick_line(get_json(ODDS_API.format(game["game_id"])).get("items") or []))
    if line is None:
        return game
    return {**game, "provider": line["provider"]["name"],
            "home_spread": line["spread"],
            "home_moneyline": line["homeTeamOdds"].get("moneyLine"),
            "away_moneyline": line["awayTeamOdds"].get("moneyLine")}


def try_add_line(game):
    """The game with its line, or None when the lookup failed."""
    try:
        return add_line(game)
    except OSError as error:   # covers every network error
        print(f"Lookup failed for game {game['game_id']}: {error}")


def update_lines(season, path):
    path = Path(path)
    saved = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=COLUMNS)
    games = finished_games(season)
    todo = [g for game_id, g in games.items() if game_id not in set(saved["game_id"])]
    with ThreadPoolExecutor(4) as pool:
        new = pd.DataFrame([g for g in pool.map(try_add_line, todo) if g], columns=COLUMNS)
    lines = pd.concat([df for df in (saved, new) if len(df)] or [new])
    lines.sort_values(["date", "game_id"]).to_csv(path, index=False)
    print(f"{len(games)} finished games, {len(new)} of {len(todo)} looked up, {lines.loc[lines['season'] == season, 'home_spread'].notna().sum()} have a line")


if __name__ == "__main__":
    update_lines(int(sys.argv[1]), sys.argv[2])
