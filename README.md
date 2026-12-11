# pytourney

A Python successor to [`tourney-manager`](https://packages.debian.org/sid/games/tourney-manager)
for managing chess-engine tournaments. The first development milestone is a
round-robin manager that delegates engine communication and the live board to
XBoard.

## Current scope

- Round-robin schedules using the circle/Berger method, including odd fields
  (with a bye each round).
- Configurable number of games per pairing; even values alternate colors in
  each pairing.
- XBoard launches each game and displays it. Engines can be configured as
  WinBoard/CECP or UCI.
- SQLite persistence, crosstable and standings commands.
- Games completed before interruption remain recorded. Ctrl-C interrupts the
  current game; it is marked interrupted and replayed when the tournament is
  run again. Games left scheduled are continued in order.
- Per-game XBoard command and output logs, plus PGN files.

Swiss tournament creation, round persistence, and execution are not yet implemented. A Dutch pairing adapter is available in `pytourney.swiss`: it reconstructs the state required by `caissify-pairings` and returns validated PyTourney pairing records. The adapter is a foundation for the subsequent Swiss tournament lifecycle work; it is not yet exposed by the CLI.

## Requirements

- Python 3.11 or later.
- XBoard installed (for playing games; not needed to create or inspect a
  tournament).
- The Dutch Swiss pairing engine `caissify-pairings==0.8.0` (installed as a
  separate runtime dependency).

## Install

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## Quick start

Copy `examples/round-robin.json` and edit engine executable paths, arguments,
protocols, and working directories. The JSON format is intentionally simple
so it can later be generated from an Org-mode engine catalogue.

```bash
# Create a database and schedule. A bare name gets the .sqlite3 extension.
pytourney engines create examples/round-robin.json

# Inspect all games before starting.
pytourney engines pairings

# Run sequentially; every game opens in XBoard.
pytourney engines run

# Inspect standings/crosstable from another terminal, even while games run.
pytourney engines crosstable
pytourney engines status

# After investigating a failed game and correcting its cause:
pytourney engines retry-failed
pytourney engines run

# The tournament ID can be supplied when a database contains several tournaments.
pytourney engines crosstable sample-rr
```

The tournament configuration is stored in SQLite, so the original JSON file is
not needed to resume. A database can contain multiple independent tournaments,
including tournaments with different engine sets and configurations. When it
contains exactly one tournament, its ID may be omitted from commands; when it
contains more than one, specify the ID. The older `--database DATABASE` syntax
is still accepted. The default number of games per pairing is two (one game
with each engine as White); set `games_per_pairing` to `1` for a single game
per pairing. The sample uses two games and is only a configuration example;
replace the placeholder engine with an installed engine before running it.

Pairings are numbered consecutively as `Game 1`, `Game 2`, and so on. The
crosstable is ordered by points and then Sonneborn-Berger score. If players
remain tied on both criteria, they share a rank; initial seed is used only to
make their display order deterministic.

## Swiss pairing adapter

The first Swiss integration milestone uses the Dutch System engine supplied by
[`caissify-pairings`](https://github.com/lexisvar/caissify_pairings). PyTourney
does not copy or vendor that implementation; it declares the package as a
separate, pinned runtime dependency.

`build_dutch_pairing_state()` reconstructs cumulative scores, colours,
float-history entries, bye eligibility, and previous opponents from player,
completed-game, and bye records. `generate_swiss_pairings()` invokes the
external Dutch engine and maps its integer pairing numbers back to PyTourney's
string player IDs. It validates that every player appears exactly once and
preserves bye, float, and absolute-criteria violation metadata.

The adapter is deliberately separate from SQLite and XBoard. Dynamic round
creation, bye persistence, and the Swiss runner will be implemented in a
subsequent milestone. The Dutch engine requires complete float history from
round 2 onward; this adapter derives it from each game's pre-round scores.

## Interruption and recovery

Press Ctrl-C while a game is running. XBoard is terminated, that game is marked
`interrupted`, and the tournament is paused. On the next `run` command, the
interrupted game is replayed; completed games are never replayed. If the
computer or process exits unexpectedly, games left in the `running` state are
recovered as interrupted on the next run. Only one runner for a database may
run at a time.

A hard power loss can happen after XBoard writes a PGN but before the database
commit. In that narrow case the game is replayed rather than trusting a PGN
whose completion was not committed. This favors avoiding false completed
results over avoiding a possible duplicate attempt. Failed games are not
silently counted as completed: the tournament remains paused. After diagnosing
and correcting the cause, use `retry-failed` and then `run` to try those games
again.

## Configuration fields

- `id`, `name`: stable tournament identifier and display name.
- `engines`: each engine has `id`, `name`, `executable`; optional `args`,
  `working_directory`, and `protocol` (`xboard` or `uci`).
- `xboard`: XBoard executable (default `xboard`).
- `xboard_args`: additional XBoard arguments.
- `games_per_pairing`: default `2`.
- `time_control.minutes`, `increment_seconds`, `moves_per_session`.

Engine commands are passed to XBoard as command strings. `args` must therefore
be a list of individual command-line arguments; do not put shell syntax in it.

## Development and CI

```bash
pytest
```

GitHub Actions runs the test suite on Python 3.11 and 3.13 for pushes and pull
requests. The tests cover schedule completeness, color balance and reversal,
configuration/CLI creation, crosstable output, interruption/resumption,
failed-game retry, SQLite concurrent reads, and XBoard execution with a fake
executable. They do not require real chess engines or a graphical desktop.

## License

MIT
