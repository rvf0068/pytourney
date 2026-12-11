"""SQLite persistence for tournament state.

The database is the durable source of truth. Writes use transactions, and
completed game results are stored atomically with their terminal status.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .models import GameResult, Player, TournamentFormat, TournamentStatus, validate_result

SCHEMA_VERSION = 1


_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tournaments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('round_robin', 'swiss')),
    rounds INTEGER,
    status TEXT NOT NULL CHECK (
        status IN ('created', 'running', 'paused', 'finished')
    ),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS players (
    tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    player_id TEXT NOT NULL,
    name TEXT NOT NULL,
    seed INTEGER NOT NULL,
    PRIMARY KEY (tournament_id, player_id),
    UNIQUE (tournament_id, seed)
);

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round_no INTEGER NOT NULL,
    board_no INTEGER NOT NULL,
    white_id TEXT NOT NULL,
    black_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('scheduled', 'running', 'completed', 'interrupted', 'failed')
    ),
    result TEXT,
    termination TEXT,
    pgn_path TEXT,
    stdout_path TEXT,
    stderr_path TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE (tournament_id, round_no, board_no),
    CHECK (white_id != black_id)
);

CREATE INDEX IF NOT EXISTS games_by_tournament_round
    ON games(tournament_id, round_no, board_no);
CREATE INDEX IF NOT EXISTS games_by_tournament_status
    ON games(tournament_id, status);
"""


class TournamentStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> "TournamentStore":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = FULL")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    @property
    def db(self) -> sqlite3.Connection:
        if self.connection is None:
            raise RuntimeError("TournamentStore must be used as a context manager")
        return self.connection

    def initialize(self) -> None:
        with self.db:
            self.db.executescript(_SCHEMA)
            row = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO schema_info(version) VALUES (?)", (SCHEMA_VERSION,)
                )
            elif row["version"] != SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema {row['version']} is not supported; "
                    f"this program supports {SCHEMA_VERSION}"
                )

    def schema_version(self) -> int:
        try:
            row = self.db.execute(
                "SELECT version FROM schema_info LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise RuntimeError("database is not initialized; run 'pytourney init'") from exc
        if row is None:
            raise RuntimeError("database has no schema version; run 'pytourney init'")
        return int(row["version"])

    def create_tournament(
        self,
        tournament_id: str,
        name: str,
        tournament_format: TournamentFormat,
        players: Iterable[Player],
        rounds: int | None = None,
    ) -> None:
        player_list = list(players)
        if len(player_list) < 2:
            raise ValueError("a tournament requires at least two players")
        if len({p.id for p in player_list}) != len(player_list):
            raise ValueError("player IDs must be unique")
        if tournament_format is TournamentFormat.SWISS:
            if rounds is None or rounds < 1:
                raise ValueError("a Swiss tournament requires rounds >= 1")
        with self.db:
            self.db.execute(
                """INSERT INTO tournaments(id, name, format, rounds, status)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    tournament_id,
                    name,
                    tournament_format.value,
                    rounds,
                    TournamentStatus.CREATED.value,
                ),
            )
            self.db.executemany(
                """INSERT INTO players(tournament_id, player_id, name, seed)
                   VALUES (?, ?, ?, ?)""",
                [
                    (tournament_id, player.id, player.name, seed)
                    for seed, player in enumerate(player_list, start=1)
                ],
            )

    def set_tournament_status(
        self, tournament_id: str, status: TournamentStatus
    ) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE tournaments
                   SET status = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (status.value, tournament_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"unknown tournament: {tournament_id}")

    def add_game(
        self,
        tournament_id: str,
        round_no: int,
        board_no: int,
        white_id: str,
        black_id: str,
    ) -> int:
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO games(
                       tournament_id, round_no, board_no, white_id, black_id, status
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    tournament_id,
                    round_no,
                    board_no,
                    white_id,
                    black_id,
                    "scheduled",
                ),
            )
            return int(cursor.lastrowid)

    def mark_game_running(
        self, game_id: int, stdout_path: str | None = None,
        stderr_path: str | None = None, pgn_path: str | None = None
    ) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='running', started_at=CURRENT_TIMESTAMP,
                       stdout_path=?, stderr_path=?, pgn_path=? WHERE id=?""",
                (stdout_path, stderr_path, pgn_path, game_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"unknown game: {game_id}")

    def complete_game(self, game_id: int, result: GameResult) -> None:
        validate_result(result.result)
        with self.db:
            cursor = self.db.execute(
                """UPDATE games
                   SET status='completed', result=?, termination=?, pgn_path=?,
                       finished_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status IN ('scheduled', 'running', 'interrupted')""",
                (
                    result.result,
                    result.termination,
                    result.pgn_path,
                    game_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    f"game {game_id} cannot be completed from its current state"
                )

    def mark_interrupted(self, game_id: int) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='interrupted'
                   WHERE id=? AND status='running'""",
                (game_id,),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not currently running")

    def standings(self, tournament_id: str) -> list[dict[str, object]]:
        tournament = self.db.execute(
            "SELECT id FROM tournaments WHERE id=?", (tournament_id,)
        ).fetchone()
        if tournament is None:
            raise KeyError(f"unknown tournament: {tournament_id}")
        players = self.db.execute(
            """SELECT player_id, name, seed FROM players
               WHERE tournament_id=? ORDER BY seed""",
            (tournament_id,),
        ).fetchall()
        games = self.db.execute(
            """SELECT white_id, black_id, result FROM games
               WHERE tournament_id=? AND status='completed'""",
            (tournament_id,),
        ).fetchall()
        table = {
            row["player_id"]: {
                "player_id": row["player_id"],
                "name": row["name"],
                "seed": row["seed"],
                "played": 0,
                "wins": 0,
                "draws": 0,
                "losses": 0,
                "points": 0.0,
            }
            for row in players
        }
        for game in games:
            white = table[game["white_id"]]
            black = table[game["black_id"]]
            white["played"] += 1
            black["played"] += 1
            result = game["result"]
            if result == "1-0":
                white["wins"] += 1
                black["losses"] += 1
                white["points"] += 1.0
            elif result == "0-1":
                black["wins"] += 1
                white["losses"] += 1
                black["points"] += 1.0
            elif result == "1/2-1/2":
                white["draws"] += 1
                black["draws"] += 1
                white["points"] += 0.5
                black["points"] += 0.5
        return sorted(
            table.values(),
            key=lambda row: (-float(row["points"]), int(row["seed"])),
        )

    def crosstable(self, tournament_id: str) -> list[dict[str, object]]:
        rows = self.db.execute(
            """SELECT round_no, board_no, white_id, black_id, result, status
               FROM games WHERE tournament_id=?
               ORDER BY round_no, board_no""",
            (tournament_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def interrupted_games(self, tournament_id: str) -> list[int]:
        rows = self.db.execute(
            """SELECT id FROM games WHERE tournament_id=? AND
               status IN ('running', 'interrupted') ORDER BY round_no, board_no""",
            (tournament_id,),
        ).fetchall()
        return [int(row["id"]) for row in rows]
