# pytourney

A Python successor to [`tourney-manager`](https://packages.debian.org/sid/games/tourney-manager)
for managing chess-engine tournaments. It delegates engine communication and
the live board to XBoard, and supports round-robin, Dutch Swiss, and knockout events.

## Current scope

- Single-elimination knockout brackets for power-of-two fields, with automatic advancement, sudden-death games, and an Armageddon tiebreak.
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

Swiss tournaments use the FIDE Dutch pairing engine from `caissify-pairings`. The first round is generated at creation, and each subsequent round is generated automatically when the previous round is complete. Pairing-allocated byes are persisted separately and included in points. The round lifecycle is managed by PyTourney; XBoard is launched only for actual games.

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

Copy `examples/round-robin.json` or `examples/swiss.json` and edit engine
executable paths, arguments, protocols, and working directories. The JSON
format is intentionally simple so it can later be generated from an Org-mode
engine catalogue.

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

## Swiss tournaments

Set `"format": "swiss"` and provide `"rounds"` in the JSON configuration.
The Dutch pairing system is used for every Swiss round. The number of rounds
and the value awarded for a pairing-allocated bye can be set with `rounds`
and `bye_value` (default `1.0`). All engine configuration fields and time
controls are the same as for round-robin events.

The first round is created with the tournament, so `pairings` can be used to
inspect it before starting. Later rounds are generated only after every game
in the current round has completed. Games are played from the highest board
number down to board 1, leaving the leading score group until last; the official
board numbers shown in pairings are unchanged. A pairing-allocated bye is stored as a
separate record, counts toward the player's points, and is not sent to XBoard.
The Dutch adapter reconstructs scores, color histories, float histories,
bye eligibility, and prior opponents from SQLite before generating a round.

For example, copy `examples/swiss.json`, edit the engine paths, and run:

```bash
pytourney club-cup create examples/swiss.json
pytourney club-cup pairings
pytourney club-cup run
```

A Swiss crosstable has one column per round. Each entry gives the opponent's
rank, the player's color (`w` or `b`), and the result from that player's point
of view; draws are shown as `½`. A bye is shown with its awarded points. A
Swiss round's pairings are numbered by round and board. A bye appears as a
pairing row but does not count as a played game. Interrupted and failed games
retain the same recovery rules as round-robin games; a later round is never
generated while a game in the current round is unfinished.

## Knockout tournaments

Set `"format": "knockout"` and provide a power-of-two number of engines (2, 4, 8, 16, ...). The input order is the seed order and determines a standard seeded bracket. `games_per_pairing` sets the number of initial games in each match; colors alternate from game to game. If a match is still tied after those games, PyTourney schedules sudden-death games, alternating colors. By default, after four sudden-death games (in addition to the configured initial match games), PyTourney schedules one Armageddon decider. Thus a match configured for two initial games reaches Armageddon after six games, while a one-game match reaches it after five. The Armageddon colors are assigned by a persisted random toss; White receives the nominal time, while Black receives half the time by default. If the decider is drawn, Black wins the match; a decisive result determines the winner normally. The defaults can be changed with the `armageddon` configuration object. Winners advance automatically after every match in the round has been decided. The final match determines the tournament champion. Knockout matches and individual games are persisted separately, so normal interruption, resume, and failed-game handling apply.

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
- `format`: `round_robin` (default), `swiss`, or `knockout`.
- `rounds`: required for Swiss tournaments; knockout rounds are derived from the field size.
- `bye_value`: points for a pairing-allocated Swiss bye (default `1.0`).
- `engines`: each engine has `id`, `name`, `executable`; optional `args`,
  `working_directory`, and `protocol` (`xboard` or `uci`).
- `xboard`: XBoard executable (default `xboard`).
- `xboard_args`: additional XBoard arguments.
- `games_per_pairing`: default `2`.
- `time_control.minutes`, `increment_seconds`, `moves_per_session`.
- `armageddon.enabled` (default `true` for knockout), `armageddon.after_sudden_death_games` (default `4`), and `armageddon.black_time_odds` (default `2.0`, so Black gets half the nominal time). Set `enabled` to `false` to retain unlimited sudden death.

Engine commands are passed to XBoard as command strings. `args` must therefore
be a list of individual command-line arguments; do not put shell syntax in it.

## Development and CI

```bash
pytest
```

GitHub Actions runs the test suite on Python 3.11 and 3.13 for pushes and pull
requests. The tests cover schedule completeness, color balance and reversal,
configuration/CLI creation, Swiss state reconstruction and round progression,
bye accounting, crosstable output, interruption/resumption, failed-game retry,
SQLite migrations and concurrent reads, knockout bracket progression and tie-breaks, and XBoard execution with a fake
executable. They do not require real chess engines or a graphical desktop.

## License

MIT
