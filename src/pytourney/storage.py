"""SQLite persistence for tournament state."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable

from .models import GameResult, Player, TournamentFormat, TournamentStatus, validate_result
from .round_robin import ScheduledGame

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tournaments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('round_robin', 'swiss')),
    rounds INTEGER,
    status TEXT NOT NULL CHECK (status IN ('created', 'running', 'paused', 'finished')),
    config_json TEXT NOT NULL DEFAULT '{}',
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
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'running', 'completed', 'interrupted', 'failed')),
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
        # Normalize relative paths and symlinks so every invocation locks the same database.
        self.path = Path(path).expanduser().resolve()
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
        self.db.executescript(_SCHEMA)
        with self.db:
            row = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
            if row is None:
                self.db.execute("INSERT INTO schema_info(version) VALUES (?)", (SCHEMA_VERSION,))
            else:
                version = int(row["version"])
                if version == 1:
                    columns = {
                        column["name"]
                        for column in self.db.execute("PRAGMA table_info(tournaments)")
                    }
                    if "config_json" not in columns:
                        self.db.execute(
                            "ALTER TABLE tournaments ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'"
                        )
                    self.db.execute("UPDATE schema_info SET version=?", (SCHEMA_VERSION,))
                elif version != SCHEMA_VERSION:
                    raise RuntimeError(
                        f"database schema {version} is unsupported; expected {SCHEMA_VERSION}"
                    )

    def schema_version(self) -> int:
        try:
            row = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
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
        config: dict | None = None,
        schedule: Iterable[ScheduledGame] | None = None,
        replace_existing: bool = False,
    ) -> None:
        player_list = list(players)
        if len(player_list) < 2:
            raise ValueError("a tournament requires at least two players")
        if len({p.id for p in player_list}) != len(player_list):
            raise ValueError("player IDs must be unique")
        if tournament_format is TournamentFormat.SWISS:
            if rounds is None or rounds < 1:
                raise ValueError("a Swiss tournament requires rounds >= 1")

        game_list = list(schedule) if schedule is not None else []
        player_ids = {player.id for player in player_list}
        for game in game_list:
            if game.white_id not in player_ids or game.black_id not in player_ids:
                raise ValueError("schedule contains a player not registered in the tournament")
            if game.white_id == game.black_id:
                raise ValueError("a player cannot play against itself")

        config_json = json.dumps(config or {}, ensure_ascii=False)
        # Replacement and full schedule insertion must succeed or roll back together.
        with self.db:
            existing = self.db.execute(
                "SELECT 1 FROM tournaments WHERE id=?", (tournament_id,)
            ).fetchone()
            if existing and not replace_existing:
                raise ValueError(
                    f"tournament {tournament_id!r} already exists; "
                    "use --replace to recreate it"
                )
            if replace_existing:
                self.db.execute("DELETE FROM tournaments WHERE id=?", (tournament_id,))
            self.db.execute(
                """INSERT INTO tournaments(id, name, format, rounds, status, config_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (tournament_id, name, tournament_format.value, rounds,
                 TournamentStatus.CREATED.value, config_json),
            )
            self.db.executemany(
                "INSERT INTO players(tournament_id, player_id, name, seed) VALUES (?, ?, ?, ?)",
                [(tournament_id, player.id, player.name, seed)
                 for seed, player in enumerate(player_list, start=1)],
            )
            self.db.executemany(
                """INSERT INTO games(tournament_id, round_no, board_no, white_id, black_id, status)
                   VALUES (?, ?, ?, ?, ?, 'scheduled')""",
                [(tournament_id, game.round_no, game.board_no, game.white_id, game.black_id)
                 for game in game_list],
            )

    def add_schedule(self, tournament_id: str, games: Iterable[ScheduledGame]) -> None:
        game_list = list(games)
        known_players = {
            row["player_id"] for row in self.db.execute(
                "SELECT player_id FROM players WHERE tournament_id=?", (tournament_id,)
            )
        }
        if not known_players:
            raise KeyError(f"unknown tournament or tournament has no players: {tournament_id}")
        for game in game_list:
            if game.white_id not in known_players or game.black_id not in known_players:
                raise ValueError("schedule contains a player not registered in the tournament")
            if game.white_id == game.black_id:
                raise ValueError("a player cannot play against itself")
        with self.db:
            self.db.executemany(
                """INSERT INTO games(tournament_id, round_no, board_no, white_id, black_id, status)
                   VALUES (?, ?, ?, ?, ?, 'scheduled')""",
                [(tournament_id, g.round_no, g.board_no, g.white_id, g.black_id)
                 for g in game_list],
            )

    def add_game(
        self, tournament_id: str, round_no: int, board_no: int,
        white_id: str, black_id: str,
    ) -> int:
        self.add_schedule(
            tournament_id,
            [ScheduledGame(round_no, board_no, white_id, black_id)],
        )
        row = self.db.execute(
            "SELECT id FROM games WHERE tournament_id=? AND round_no=? AND board_no=?",
            (tournament_id, round_no, board_no),
        ).fetchone()
        return int(row["id"])

    def set_tournament_status(self, tournament_id: str, status: TournamentStatus) -> None:
        with self.db:
            cursor = self.db.execute(
                "UPDATE tournaments SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (status.value, tournament_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"unknown tournament: {tournament_id}")

    def tournament(self, tournament_id: str) -> dict:
        row = self.db.execute("SELECT * FROM tournaments WHERE id=?", (tournament_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown tournament: {tournament_id}")
        value = dict(row)
        value["config"] = json.loads(value.pop("config_json"))
        return value

    def tournaments(self) -> list[dict]:
        """List tournaments stored in this database, oldest first."""
        return [dict(row) for row in self.db.execute(
            """SELECT id, name, format, status FROM tournaments
               ORDER BY created_at, id"""
        )]

    def players(self, tournament_id: str) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            "SELECT player_id, name, seed FROM players WHERE tournament_id=? ORDER BY seed",
            (tournament_id,),
        )]

    def games(self, tournament_id: str) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            """SELECT * FROM games WHERE tournament_id=?
               ORDER BY round_no, board_no""", (tournament_id,),
        )]

    def next_game(self, tournament_id: str) -> dict | None:
        row = self.db.execute(
            """SELECT * FROM games WHERE tournament_id=? AND status IN ('scheduled','interrupted')
               ORDER BY round_no, board_no LIMIT 1""", (tournament_id,),
        ).fetchone()
        return dict(row) if row else None

    def recover_running_games(self, tournament_id: str) -> int:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='interrupted'
                   WHERE tournament_id=? AND status='running'""", (tournament_id,),
            )
            return cursor.rowcount

    def requeue_failed_games(self, tournament_id: str) -> int:
        """Make failed games eligible for another attempt after diagnosis."""
        self.tournament(tournament_id)
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='scheduled', result=NULL, termination=NULL,
                       finished_at=NULL
                   WHERE tournament_id=? AND status='failed'""",
                (tournament_id,),
            )
            return cursor.rowcount

    def mark_game_running(
        self, game_id: int, *, pgn_path: str, stdout_path: str, stderr_path: str
    ) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='running', result=NULL, termination=NULL,
                       started_at=CURRENT_TIMESTAMP, finished_at=NULL,
                       pgn_path=?, stdout_path=?, stderr_path=?
                   WHERE id=? AND status IN ('scheduled','interrupted')""",
                (pgn_path, stdout_path, stderr_path, game_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not available to run")

    def complete_game(self, game_id: int, result: GameResult) -> None:
        validate_result(result.result)
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='completed', result=?, termination=?,
                       pgn_path=COALESCE(?, pgn_path), finished_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='running'""",
                (result.result, result.termination, result.pgn_path, game_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not running")

    def mark_game_interrupted(self, game_id: int, reason: str = "interrupted") -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='interrupted', termination=?,
                       finished_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'""",
                (reason, game_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not running")

    def mark_game_failed(self, game_id: int, reason: str) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE games SET status='failed', termination=?,
                       finished_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'""",
                (reason, game_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not running")

    def standings(self, tournament_id: str) -> list[dict[str, object]]:
        """Return standings ordered by points, then Sonneborn-Berger score."""
        self.tournament(tournament_id)
        players = self.players(tournament_id)
        table = {
            row["player_id"]: {
                "player_id": row["player_id"], "name": row["name"], "seed": row["seed"],
                "played": 0, "wins": 0, "draws": 0, "losses": 0, "points": 0.0,
                "sonneborn_berger": 0.0,
            } for row in players
        }
        points_against: dict[str, dict[str, float]] = {
            player_id: {} for player_id in table
        }
        for game in self.db.execute(
            "SELECT white_id, black_id, result FROM games WHERE tournament_id=? AND status='completed'",
            (tournament_id,),
        ):
            white_id, black_id, result = game["white_id"], game["black_id"], game["result"]
            white, black = table[white_id], table[black_id]
            white["played"] += 1
            black["played"] += 1
            if result == "1-0":
                white_points, black_points = 1.0, 0.0
                white["wins"] += 1
                black["losses"] += 1
            elif result == "0-1":
                white_points, black_points = 0.0, 1.0
                black["wins"] += 1
                white["losses"] += 1
            elif result == "1/2-1/2":
                white_points = black_points = 0.5
                white["draws"] += 1
                black["draws"] += 1
            else:
                # Completed games are constrained to valid results by complete_game.
                continue
            white["points"] += white_points
            black["points"] += black_points
            points_against[white_id][black_id] = (
                points_against[white_id].get(black_id, 0.0) + white_points
            )
            points_against[black_id][white_id] = (
                points_against[black_id].get(white_id, 0.0) + black_points
            )

        # Each point scored against an opponent is weighted by that opponent's
        # final tournament score. A win contributes one opponent score; a draw
        # contributes half, including when two games are played per pairing.
        for player_id, row in table.items():
            row["sonneborn_berger"] = sum(
                score * float(table[opponent_id]["points"])
                for opponent_id, score in points_against[player_id].items()
            )

        return sorted(
            table.values(),
            key=lambda row: (
                -float(row["points"]),
                -float(row["sonneborn_berger"]),
                int(row["seed"]),
            ),
        )

    def crosstable_data(
        self, tournament_id: str
    ) -> tuple[list[dict], dict[tuple[str, str], float]]:
        players = self.players(tournament_id)
        scores: dict[tuple[str, str], float] = {}
        for game in self.db.execute(
            """SELECT white_id, black_id, result FROM games
               WHERE tournament_id=? AND status='completed'""", (tournament_id,),
        ):
            white, black, result = game["white_id"], game["black_id"], game["result"]
            white_points = 1.0 if result == "1-0" else 0.5 if result == "1/2-1/2" else 0.0
            black_points = 1.0 if result == "0-1" else 0.5 if result == "1/2-1/2" else 0.0
            scores[(white, black)] = scores.get((white, black), 0.0) + white_points
            scores[(black, white)] = scores.get((black, white), 0.0) + black_points
        return players, scores
