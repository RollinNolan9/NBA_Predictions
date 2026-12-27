# NBA Predictions

Elo ratings, playoff odds and a point-margin model for the NBA, rebuilt from 2001-02 through yesterday's games.

Lost Access to the Original account so this is my work just copied from the old repo

## Rebuild everything

1. Install [R](https://cran.r-project.org) 4.3 or later and [Quarto](https://quarto.org/docs/get-started/).
2. Set `data_dir` in `config.yml` to an existing folder. All inputs and outputs go there.
3. Run, from this folder:

   ```
   Rscript rebuild.R
   ```

The first run also installs the pinned R packages (`renv.lock`), Python 3.13 and the pinned Python packages (`requirements.txt`). The report is written to `NBA Elo Code.html`.

A rebuild takes about two minutes after that and needs an internet connection.

## Injuries and rest

`player_impact.py` turns injuries into numbers. A missing player counts for their expected minutes times how far their recent production is above a replacement player's, so a star out costs a lot and a tenth man almost nothing. A new absence counts for more than an old one, because team ratings adjust to a long absence.

Predictions for today's games use ESPN's injury list at the time you run the rebuild, so run it as close to tip-off as you can. Players listed as day-to-day count as playing. They are saved to `NBA Predictions Today.csv`.

## No-money test

`live_test.py` checks whether the betting line moves toward the model before tip-off. After a rebuild, `python live_test.py snapshot DATA_DIR LOG_DIR` saves today's predictions, injuries and lines together. `python live_test.py report LOG_DIR` scores every snapshot so far. The rules for deciding are at the top of the file.

## Tests

`python -m unittest` checks the injury features, team records, line downloads and the no-money test's scoring.

## Settings

Everything adjustable is in `config.yml`: data folder, seasons, number of simulations, the backtest and the playoff bracket.

- **Season:** `auto` picks the season in progress, so nothing needs changing each year.
- **Playoff bracket:** until you fill in `playoff_series`, seeds are projected from the current standings, using win percentage and then Elo rather than the NBA's full tiebreakers. Fill it in once the real bracket is set. Playoff games already played are counted from the schedule.
- **Backtest:** `run_backtest: true` replays every season from 2013-14 up to the test season against the betting line. The first run downloads those lines, which takes about 15 minutes. Every run then trains 24 models, which takes about 10 minutes.
