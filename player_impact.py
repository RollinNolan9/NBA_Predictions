"""Rest and injury features for every NBA game, using only what was known before tip-off.

Usage: python player_impact.py PLAYER_BOX_CSV SCHEDULE_CSV OUTPUT_CSV [TODAY]

With TODAY (YYYY-MM-DD), games scheduled that day are added using ESPN's current
injury list. Players listed as out are missing; day-to-day players count as playing,
even when they have been away for a while.

How an injury is measured
1. Each player has a running production rate (game score per minute) and
   plus-minus rate from earlier games only. Recent games count more, and players
   with few minutes are pulled toward the average.
2. A player is missing when they are in the team's rotation this season but did not
   play, unless the box score gives a coach's decision as the reason.
3. A team's missing value is the sum over its missing players of expected
   minutes x (rate - replacement level). A star out for 36 minutes costs a lot,
   and a tenth man costs almost nothing.
4. A lineup's value is the average rate of the players available today, weighted by
   expected minutes. It moves at once when a player is traded or returns.
5. Team ratings adjust to a long absence as the losses come in. "New" missing
   value is today's missing value minus its recent average, so it is large when a
   star has just gone down and fades when they have been out for weeks.

For past games, who played is taken from the box score, which stands in for the
final injury report shortly before tip-off.
"""
import re
import sys

import numpy as np
import pandas as pd

from betting_lines import get_json

GAME_DECAY = 0.97         # weight kept per player game; half-life of about 23 games
MINUTES_DECAY = 0.85      # expected minutes follow a player's role more quickly
ABSENCE_DECAY = 0.93      # how fast team ratings absorb an absence; half-life of about 10 games
PRIOR_MINUTES = 250       # minutes of average play mixed into every player's rate
ROTATION_MINUTES = 12     # expected minutes needed to count as a rotation player
REPLACEMENT = 0.75        # replacement production as a share of the league average
LEAGUE_GAME_SCORE = 0.40  # typical game score per minute
MAX_REST = 5              # more days off than this count the same
RECENT_GAMES = 10         # a player unseen for this many team games is not in today's lineup,
                          # unless ESPN lists them as day-to-day
INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"

# player box score columns used below
COLUMNS = ["game_id", "season", "game_date", "game_date_time", "athlete_id", "team_id", "minutes",
           "field_goals_made", "field_goals_attempted", "free_throws_made",
           "free_throws_attempted", "offensive_rebounds", "defensive_rebounds",
           "assists", "steals", "blocks", "turnovers", "fouls", "points",
           "plus_minus", "reason"]

TEAM_FEATURES = ["rest", "back_to_back", "games_last_7",
                 "missing_minutes", "missing_value", "missing_plus_minus", "missing_best",
                 "new_missing_minutes", "new_missing_value", "new_missing_plus_minus",
                 "lineup_value", "lineup_plus_minus"]


def load_player_games(path):
    box = pd.read_csv(path, usecols=COLUMNS, low_memory=False)
    # ESPN numbers the NBA teams 1 to 30. All-Star sides come after that, and
    # would otherwise count as the player's latest team.
    box = box[box["team_id"] <= 30].copy()
    box["minutes"] = box["minutes"].fillna(0)
    box["plus_minus"] = pd.to_numeric(box["plus_minus"].astype(str).str.lstrip("+"),
                                      errors="coerce").fillna(0)
    box["game_score"] = (
        box["points"] + 0.4 * box["field_goals_made"] - 0.7 * box["field_goals_attempted"]
        - 0.4 * (box["free_throws_attempted"] - box["free_throws_made"])
        + 0.7 * box["offensive_rebounds"] + 0.3 * box["defensive_rebounds"]
        + box["steals"] + 0.7 * box["assists"] + 0.7 * box["blocks"]
        - 0.4 * box["fouls"] - box["turnovers"]).fillna(0)
    box["coach"] = box["reason"].astype(str).str.contains("COACH", case=False)
    return box.sort_values(["game_date", "game_date_time", "game_id"], kind="stable")


class Player:
    __slots__ = ("minutes", "game_score", "plus_minus", "expected", "team", "last_game")

    def __init__(self):
        self.minutes = self.game_score = self.plus_minus = 0.0
        self.expected = None
        self.team = self.last_game = None

    def rates(self):
        """Game score and plus-minus per minute, pulled toward the average."""
        total = self.minutes + PRIOR_MINUTES
        return ((self.game_score + PRIOR_MINUTES * LEAGUE_GAME_SCORE) / total,
                self.plus_minus / total)

    def add_game(self, minutes, game_score, plus_minus):
        self.minutes = GAME_DECAY * self.minutes + minutes
        self.game_score = GAME_DECAY * self.game_score + game_score
        self.plus_minus = GAME_DECAY * self.plus_minus + plus_minus
        self.expected = (minutes if self.expected is None else
                         MINUTES_DECAY * self.expected + (1 - MINUTES_DECAY) * minutes)


def injured_players():
    """ESPN ids of the players listed as out, and as day-to-day, right now."""
    listed = {"Out": set(), "Day-To-Day": set()}
    for injury in (i for team in get_json(INJURIES_URL)["injuries"] for i in team["injuries"]):
        links = " ".join(link["href"] for link in injury["athlete"].get("links", []))
        match = re.search(r"/id/(\d+)", links)
        if match and injury["status"] in listed:
            listed[injury["status"]].add(int(match.group(1)))
    if not listed["Out"]:
        raise ValueError("ESPN's injury list came back empty")
    return listed["Out"], listed["Day-To-Day"]


def lineup_features(missing_players, available_players, usual):
    """Describe one team's absences and the lineup that is left."""
    missing = np.zeros(3)
    best = 0.0
    for player in missing_players:
        rate, plus_minus = player.rates()
        value = player.expected * (rate - REPLACEMENT * LEAGUE_GAME_SCORE)
        missing += (player.expected, value, player.expected * plus_minus)
        best = max(best, value)
    weight = sum(p.expected for p in available_players)
    lineup = np.array([LEAGUE_GAME_SCORE, 0.0])
    if weight:
        lineup = np.array([p.rates() for p in available_players]).T @ [p.expected for p in available_players] / weight
    return missing, (*missing, best, *(missing - usual), *(240 * lineup))


def absence_features(box, upcoming=(), out=frozenset(), day_to_day=frozenset()):
    """One row per team and game.

    upcoming lists (game_id, team_id, season) for games not played yet, out holds
    the ids of the players who will miss them, and day_to_day of those who may play.
    """
    players, rosters, absorbed, team_games, rows = {}, {}, {}, {}, []

    def missing_from(team, athletes):
        # skip players who have since appeared for another team
        return [p for p in map(players.get, athletes)
                if p.team == team and p.expected >= ROTATION_MINUTES]

    fields = ["athlete_id", "minutes", "game_score", "plus_minus", "coach"]
    for (_, game_id, team, season), group in box.groupby(
            ["game_date", "game_id", "team_id", "season"], sort=False):
        lines = list(zip(*(group[f].tolist() for f in fields)))
        played = {line[0] for line in lines if line[1] > 0}
        benched = {line[0] for line in lines if line[1] <= 0 and line[4]}
        key = (team, season)
        roster = rosters.setdefault(key, set())
        team_games[key] = team_games.get(key, 0) + 1

        # everything here uses earlier games only, apart from who is available today
        usual = absorbed.get(key, np.zeros(3))
        missing, features = lineup_features(
            missing_from(team, roster - played - benched),
            [players[a] for a in played | benched if a in players], usual)
        rows.append((game_id, team, *features))
        absorbed[key] = ABSENCE_DECAY * usual + (1 - ABSENCE_DECAY) * missing

        for athlete, minutes, game_score, plus_minus, _ in lines:
            if minutes > 0:
                player = players.setdefault(athlete, Player())
                player.add_game(minutes, game_score, plus_minus)
                player.team = team
                player.last_game = team_games[key]
                roster.add(athlete)

    for game_id, team, season in upcoming:
        key = (team, season)
        roster = rosters.get(key, set())
        available = [players[a] for a in roster - out if players[a].team == team
                     and (a in day_to_day or team_games[key] - players[a].last_game < RECENT_GAMES)]
        _, features = lineup_features(missing_from(team, roster & out), available,
                                      absorbed.get(key, np.zeros(3)))
        rows.append((game_id, team, *features))
    return pd.DataFrame(rows, columns=["game_id", "team_id", *TEAM_FEATURES[3:]])


def rest_features(schedule):
    """Rest before every scheduled game, one row per team and game."""
    games = pd.concat([
        schedule[["game_id", "season", "game_date", f"{side}_id"]].rename(columns={f"{side}_id": "team_id"})
        for side in ("home", "away")])
    games["day"] = pd.to_datetime(games["game_date"].astype(str).str[:10])
    games = games.sort_values(["team_id", "day", "game_id"])
    by_team = games.groupby(["team_id", "season"])["day"]
    days = (games["day"] - by_team.shift(1)).dt.days
    games["rest"] = (days - 1).clip(0, MAX_REST).fillna(MAX_REST)
    games["back_to_back"] = (days == 1).astype(int)
    games["games_last_7"] = sum(((games["day"] - by_team.shift(k)).dt.days <= 6).astype(int)
                                for k in range(1, 5))
    return games[["game_id", "team_id", "rest", "back_to_back", "games_last_7"]]


def build_features(player_box_path, schedule_path, output_path, today=None):
    schedule = pd.read_csv(schedule_path, low_memory=False,
                           usecols=["game_id", "season", "game_date", "home_id", "away_id"])
    upcoming, out, day_to_day = [], frozenset(), frozenset()
    if today:
        games = schedule[schedule["game_date"].astype(str).str[:10] == today]
        upcoming = [(g.game_id, team, g.season) for g in games.itertuples() for team in (g.home_id, g.away_id)]
        if upcoming:
            out, day_to_day = injured_players()
    absences = absence_features(load_player_games(player_box_path), upcoming, out, day_to_day)
    team_games = rest_features(schedule).merge(absences, on=["game_id", "team_id"], how="left")
    features = schedule[["game_id", "home_id", "away_id"]]
    for side in ("home", "away"):
        features = features.merge(
            team_games.rename(columns={"team_id": f"{side}_id",
                                       **{f: f"{side}_{f}" for f in TEAM_FEATURES}}),
            on=["game_id", f"{side}_id"], how="left")
    for f in TEAM_FEATURES:
        features[f"diff_{f}"] = features[f"home_{f}"] - features[f"away_{f}"]
    features.drop(columns=["home_id", "away_id"]).to_csv(output_path, index=False)
    print(f"Rest and injury features saved for {len(features)} games, {len(upcoming) // 2} of them today")


if __name__ == "__main__":
    build_features(*sys.argv[1:5])
