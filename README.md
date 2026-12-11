# pytourney

A Python successor to `tourney-manager` for managing chess-engine tournaments.

The project aims to retain XBoard as the game runner and graphical board while
moving tournament scheduling, Swiss pairings, standings, persistence, and
diagnostics into Python.

## Design goals

- Round-robin and Swiss tournaments.
- No repeated opponents in Swiss tournaments.
- Accessible crosstables and standings at any time.
- Interruptible and resumable tournaments, with durable state.
- XBoard support for UCI and WinBoard engines.
- Per-game PGN, command, process, and diagnostic logs.
- Engine definitions importable from an external catalogue (including an
  Org-mode-based workflow).

## Status

Early development. The initial version establishes the project structure and
persistent tournament model. It does **not** yet launch engines or implement
Swiss pairings.

## Development

Requires Python 3.11 or later.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
pytest
```

## CLI

The initial CLI provides project and database scaffolding. Tournament
creation, pairing, execution, crosstables, and resume commands will be added
incrementally.

```bash
pytourney --help
```

## Data and recovery

Tournament state is stored in SQLite. A game is only considered completed
after its result and metadata have been committed transactionally. The design
will distinguish a completed game from a game interrupted while its engines
were running; interrupted games must not silently count as completed.

## License

MIT
