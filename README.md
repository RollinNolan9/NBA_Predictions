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

The team stats come from stats.nba.com, which often blocks cloud servers. Run it from a home connection.

## Settings

Everything adjustable is in `config.yml`: data folder, seasons, number of simulations and the playoff bracket.

- **Season:** `auto` picks the season in progress, so nothing needs changing each year.
- **Playoff bracket:** until you fill in `playoff_series`, seeds are projected from the current standings, using win percentage and then Elo rather than the NBA's full tiebreakers. Fill it in once the real bracket is set.
