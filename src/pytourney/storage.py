"""SQLite persistence for tournament state."""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from typing import Iterable

from .models import (
    GameResult, Player, TournamentFormat, TournamentStatus,
    validate_bye_value, validate_result,
)
from .round_robin import ScheduledGame

SCHEMA_VERSION = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tournaments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('round_robin', 'swiss', 'knockout')),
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
    float_type TEXT,
    violations_json TEXT NOT NULL DEFAULT '[]',
    match_no INTEGER,
    game_no INTEGER,
    UNIQUE (tournament_id, round_no, board_no),
    CHECK (white_id != black_id)
);
CREATE INDEX IF NOT EXISTS games_by_tournament_round
    ON games(tournament_id, round_no, board_no);
CREATE INDEX IF NOT EXISTS games_by_tournament_status
    ON games(tournament_id, status);
CREATE TABLE IF NOT EXISTS byes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round_no INTEGER NOT NULL,
    board_no INTEGER NOT NULL,
    player_id TEXT NOT NULL,
    bye_type TEXT NOT NULL CHECK (bye_type IN ('U', 'F', 'H', 'Z')),
    points REAL NOT NULL,
    float_type TEXT,
    violations_json TEXT NOT NULL DEFAULT '[]',
    UNIQUE (tournament_id, round_no, board_no),
    UNIQUE (tournament_id, round_no, player_id)
);
CREATE INDEX IF NOT EXISTS byes_by_tournament_round
    ON byes(tournament_id, round_no, board_no);
CREATE TABLE IF NOT EXISTS knockout_matches (
    tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round_no INTEGER NOT NULL,
    match_no INTEGER NOT NULL,
    player1_id TEXT NOT NULL,
    player2_id TEXT NOT NULL,
    winner_id TEXT,
    base_games INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'in_progress', 'completed')),
    PRIMARY KEY (tournament_id, round_no, match_no),
    CHECK (player1_id != player2_id)
);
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
        current = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
        migrating_v3 = current is not None and int(current["version"]) <= 3
        if migrating_v3:
            self.db.execute("PRAGMA foreign_keys = OFF")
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
                    version = 2
                    self.db.execute("UPDATE schema_info SET version=2")
                if version == 2:
                    columns = {
                        column["name"]
                        for column in self.db.execute("PRAGMA table_info(games)")
                    }
                    if "float_type" not in columns:
                        self.db.execute("ALTER TABLE games ADD COLUMN float_type TEXT")
                    if "violations_json" not in columns:
                        self.db.execute(
                            "ALTER TABLE games ADD COLUMN violations_json TEXT NOT NULL DEFAULT '[]'"
                        )
                    version = 3
                    self.db.execute("UPDATE schema_info SET version=3")
                if version == 3:
                    self.db.execute("""CREATE TABLE tournaments_new (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL,
                        format TEXT NOT NULL CHECK (format IN ('round_robin', 'swiss', 'knockout')),
                        rounds INTEGER,
                        status TEXT NOT NULL CHECK (status IN ('created', 'running', 'paused', 'finished')),
                        config_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )""")
                    self.db.execute("""INSERT INTO tournaments_new
                        SELECT id, name, format, rounds, status, config_json, created_at, updated_at
                        FROM tournaments""")
                    self.db.execute("DROP TABLE tournaments")
                    self.db.execute("ALTER TABLE tournaments_new RENAME TO tournaments")
                    game_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(games)")}
                    if "match_no" not in game_columns:
                        self.db.execute("ALTER TABLE games ADD COLUMN match_no INTEGER")
                    if "game_no" not in game_columns:
                        self.db.execute("ALTER TABLE games ADD COLUMN game_no INTEGER")
                    self.db.execute("""CREATE TABLE IF NOT EXISTS knockout_matches (
                        tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                        round_no INTEGER NOT NULL, match_no INTEGER NOT NULL,
                        player1_id TEXT NOT NULL, player2_id TEXT NOT NULL,
                        winner_id TEXT, base_games INTEGER NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('scheduled', 'in_progress', 'completed')),
                        PRIMARY KEY (tournament_id, round_no, match_no),
                        CHECK (player1_id != player2_id)
                    )""")
                    self.db.execute("UPDATE schema_info SET version=4")
                    version = 4
                if version != SCHEMA_VERSION:
                    raise RuntimeError(
                        f"database schema {version} is unsupported; expected {SCHEMA_VERSION}"
                    )

        if migrating_v3:
            self.db.execute("PRAGMA foreign_keys = ON")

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
        initial_swiss_pairings: Iterable[object] | None = None,
        bye_value: float = 1.0,
        initial_knockout_pairings: Iterable[object] | None = None,
        games_per_match: int = 2,
    ) -> None:
        player_list = list(players)
        if len(player_list) < 2:
            raise ValueError("a tournament requires at least two players")
        if len({p.id for p in player_list}) != len(player_list):
            raise ValueError("player IDs must be unique")
        if tournament_format is TournamentFormat.SWISS:
            if rounds is None or rounds < 1:
                raise ValueError("a Swiss tournament requires rounds >= 1")
        if tournament_format is TournamentFormat.KNOCKOUT:
            if len(player_list) < 2 or len(player_list) & (len(player_list) - 1):
                raise ValueError("a knockout tournament requires a power-of-two number of players")
            if initial_knockout_pairings is None:
                raise ValueError("initial knockout pairings are required")
            if isinstance(games_per_match, bool) or not isinstance(games_per_match, int) or games_per_match < 1:
                raise ValueError("games_per_match must be a positive integer")

        game_list = list(schedule) if schedule is not None else []
        player_ids = {player.id for player in player_list}
        for game in game_list:
            if game.white_id not in player_ids or game.black_id not in player_ids:
                raise ValueError("schedule contains a player not registered in the tournament")
            if game.white_id == game.black_id:
                raise ValueError("a player cannot play against itself")

        initial_game_rows = []
        initial_bye_rows = []
        if initial_swiss_pairings is not None:
            if tournament_format is not TournamentFormat.SWISS:
                raise ValueError("initial Swiss pairings require a Swiss tournament")
            if game_list:
                raise ValueError("supply either a schedule or initial Swiss pairings, not both")
            initial_bye_value = validate_bye_value(bye_value)
            seen: set[str] = set()
            board_numbers: set[int] = set()
            bye_points = {
                "U": initial_bye_value, "F": 1.0, "H": 0.5, "Z": 0.0
            }
            for pairing in initial_swiss_pairings:
                board_no = getattr(pairing, "board_no", None)
                white_id = getattr(pairing, "white_id", None)
                black_id = getattr(pairing, "black_id", None)
                float_type = getattr(pairing, "float_type", None)
                violations = getattr(pairing, "violations", ())
                if isinstance(board_no, bool) or not isinstance(board_no, int) or board_no < 1:
                    raise ValueError("Swiss pairing board numbers must be positive integers")
                if board_no in board_numbers:
                    raise ValueError(f"duplicate Swiss board number: {board_no}")
                board_numbers.add(board_no)
                if not isinstance(white_id, str) or white_id not in player_ids:
                    raise ValueError(f"Swiss pairing has an unknown player: {white_id!r}")
                participants = [white_id]
                if black_id is not None:
                    if not isinstance(black_id, str) or black_id not in player_ids:
                        raise ValueError(f"Swiss pairing has an unknown player: {black_id!r}")
                    if black_id == white_id:
                        raise ValueError("a player cannot play against itself")
                    participants.append(black_id)
                if any(player_id in seen for player_id in participants):
                    raise ValueError("a player appears more than once in the Swiss round")
                seen.update(participants)
                if float_type is not None and float_type not in {"up", "down", "none"}:
                    raise ValueError(f"invalid float type: {float_type!r}")
                if not isinstance(violations, (list, tuple)) or not all(
                    isinstance(value, str) for value in violations
                ):
                    raise ValueError("pairing violations must be strings")
                violations_json = json.dumps(list(violations), ensure_ascii=False)
                if black_id is None:
                    bye_type = getattr(pairing, "bye_type", None)
                    if bye_type not in bye_points:
                        raise ValueError(f"invalid Swiss bye type: {bye_type!r}")
                    initial_bye_rows.append((
                        tournament_id, 1, board_no, white_id, bye_type,
                        bye_points[bye_type], float_type, violations_json,
                    ))
                else:
                    initial_game_rows.append((
                        tournament_id, 1, board_no, white_id, black_id,
                        "scheduled", float_type, violations_json,
                    ))
            if seen != player_ids:
                raise ValueError(
                    "initial Swiss round must pair every registered player exactly once; "
                    f"missing={sorted(player_ids - seen)}"
                )

        knockout_rows = []
        if initial_knockout_pairings is not None:
            if tournament_format is not TournamentFormat.KNOCKOUT:
                raise ValueError("initial knockout pairings require a knockout tournament")
            if game_list:
                raise ValueError("knockout pairings cannot be combined with a separate schedule")
            from .knockout import game_schedule
            pairings = list(initial_knockout_pairings)
            expected_matches = len(player_list) // 2
            match_numbers: set[int] = set()
            paired_players: set[str] = set()
            for pairing in pairings:
                match_no = getattr(pairing, "match_no", None)
                player1 = getattr(pairing, "player1_id", None)
                player2 = getattr(pairing, "player2_id", None)
                if isinstance(match_no, bool) or not isinstance(match_no, int) or match_no < 1:
                    raise ValueError("knockout match numbers must be positive integers")
                if match_no in match_numbers:
                    raise ValueError(f"duplicate knockout match number: {match_no}")
                match_numbers.add(match_no)
                if not isinstance(player1, str) or player1 not in player_ids:
                    raise ValueError(f"knockout match has an unknown player: {player1!r}")
                if not isinstance(player2, str) or player2 not in player_ids:
                    raise ValueError(f"knockout match has an unknown player: {player2!r}")
                if player1 == player2:
                    raise ValueError("a player cannot play against itself in a knockout match")
                if player1 in paired_players or player2 in paired_players:
                    raise ValueError("a player appears in more than one first-round knockout match")
                paired_players.update((player1, player2))
            if len(pairings) != expected_matches or match_numbers != set(range(1, expected_matches + 1)):
                raise ValueError("first knockout round must contain consecutive match numbers and pair every player exactly once")
            if paired_players != player_ids:
                raise ValueError("first knockout round must pair every registered player exactly once")
            game_list = game_schedule(1, pairings, games_per_match)
            knockout_rows = [
                (tournament_id, 1, p.match_no, p.player1_id, p.player2_id,
                 games_per_match, "scheduled") for p in pairings
            ]
        config_json = json.dumps(config or {}, ensure_ascii=False)
        # Tournament rows, players, and the initial schedule/bye rows commit
        # together so a failed initial round cannot leave a partial tournament.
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
            if initial_swiss_pairings is None:
                self.db.executemany(
                    """INSERT INTO games(
                           tournament_id, round_no, board_no, white_id, black_id,
                           status, match_no, game_no
                       ) VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?)""",
                    [(tournament_id, game.round_no, game.board_no, game.white_id,
                      game.black_id, game.match_no, game.game_no) for game in game_list],
                )
                if initial_knockout_pairings is not None:
                    self.db.executemany(
                        """INSERT INTO knockout_matches(
                               tournament_id, round_no, match_no, player1_id, player2_id,
                               base_games, status
                           ) VALUES (?, ?, ?, ?, ?, ?, ?)""", knockout_rows,
                    )
            else:
                self.db.executemany(
                    """INSERT INTO games(
                           tournament_id, round_no, board_no, white_id, black_id,
                           status, float_type, violations_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    initial_game_rows,
                )
                self.db.executemany(
                    """INSERT INTO byes(
                           tournament_id, round_no, board_no, player_id, bye_type,
                           points, float_type, violations_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    initial_bye_rows,
                )

    def knockout_matches(self, tournament_id: str, round_no: int | None = None) -> list[dict]:
        self.tournament(tournament_id)
        if round_no is None:
            rows = self.db.execute(
                "SELECT * FROM knockout_matches WHERE tournament_id=? ORDER BY round_no, match_no",
                (tournament_id,),
            )
        else:
            rows = self.db.execute(
                "SELECT * FROM knockout_matches WHERE tournament_id=? AND round_no=? ORDER BY match_no",
                (tournament_id, round_no),
            )
        return [dict(row) for row in rows]

    def knockout_match_games(self, tournament_id: str, round_no: int, match_no: int) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            """SELECT * FROM games WHERE tournament_id=? AND round_no=? AND match_no=?
               ORDER BY game_no""", (tournament_id, round_no, match_no),
        )]

    def add_knockout_game(self, tournament_id: str, round_no: int, match_no: int) -> int:
        match = next((row for row in self.knockout_matches(tournament_id, round_no)
                      if row["match_no"] == match_no), None)
        if match is None:
            raise KeyError(f"unknown knockout match {round_no}.{match_no}")
        if match["status"] == "completed":
            raise ValueError("cannot add a game to a completed knockout match")
        previous = self.knockout_match_games(tournament_id, round_no, match_no)
        if previous and previous[-1]["status"] != "completed":
            raise ValueError("the previous game in this match is not complete")
        game_no = len(previous) + 1
        white, black = match["player1_id"], match["player2_id"]
        if game_no % 2 == 0:
            white, black = black, white
        board = self.db.execute(
            "SELECT COALESCE(MAX(board_no), 0) AS n FROM games WHERE tournament_id=? AND round_no=?",
            (tournament_id, round_no),
        ).fetchone()
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO games(tournament_id, round_no, board_no, white_id, black_id,
                       status, match_no, game_no)
                   VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?)""",
                (tournament_id, round_no, int(board["n"]) + 1, white, black, match_no, game_no),
            )
            self.db.execute(
                """UPDATE knockout_matches SET status='in_progress'
                   WHERE tournament_id=? AND round_no=? AND match_no=?""",
                (tournament_id, round_no, match_no),
            )
            return int(cursor.lastrowid)

    def set_knockout_match_winner(self, tournament_id: str, round_no: int,
                                  match_no: int, winner_id: str) -> None:
        with self.db:
            cursor = self.db.execute(
                """UPDATE knockout_matches SET winner_id=?, status='completed'
                   WHERE tournament_id=? AND round_no=? AND match_no=? AND winner_id IS NULL""",
                (winner_id, tournament_id, round_no, match_no),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("knockout match is already decided or does not exist")

    def knockout_round_complete(self, tournament_id: str, round_no: int) -> bool:
        rows = self.knockout_matches(tournament_id, round_no)
        return bool(rows) and all(row["status"] == "completed" for row in rows)

    def add_knockout_round(self, tournament_id: str, round_no: int,
                            winners: list[str], games_per_match: int) -> None:
        if len(winners) < 2 or len(winners) % 2:
            raise ValueError("a subsequent knockout round requires an even number of at least two winners")
        from .knockout import KnockoutPairing, game_schedule
        pairings = [KnockoutPairing(i + 1, winners[2*i], winners[2*i + 1])
                    for i in range(len(winners) // 2)]
        games = game_schedule(round_no, pairings, games_per_match)
        with self.db:
            latest = self.db.execute(
                "SELECT COALESCE(MAX(round_no), 0) AS n FROM knockout_matches WHERE tournament_id=?",
                (tournament_id,),
            ).fetchone()
            latest_round = int(latest["n"])
            if round_no != latest_round + 1:
                raise ValueError("knockout rounds must be generated consecutively")
            if latest_round and not self.knockout_round_complete(tournament_id, latest_round):
                raise ValueError("cannot generate a knockout round before the previous round is complete")
            self.db.executemany(
                """INSERT INTO knockout_matches(tournament_id, round_no, match_no,
                       player1_id, player2_id, base_games, status)
                   VALUES (?, ?, ?, ?, ?, ?, 'scheduled')""",
                [(tournament_id, round_no, p.match_no, p.player1_id, p.player2_id,
                  games_per_match) for p in pairings],
            )
            self.db.executemany(
                """INSERT INTO games(tournament_id, round_no, board_no, white_id, black_id,
                       status, match_no, game_no)
                   VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?)""",
                [(tournament_id, g.round_no, g.board_no, g.white_id, g.black_id,
                  g.match_no, g.game_no) for g in games],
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

    def byes(self, tournament_id: str) -> list[dict]:
        rows = self.db.execute(
            """SELECT * FROM byes WHERE tournament_id=?
               ORDER BY round_no, board_no""", (tournament_id,),
        )
        result = []
        for row in rows:
            value = dict(row)
            value["violations"] = json.loads(value.pop("violations_json"))
            result.append(value)
        return result

    def latest_swiss_round(self, tournament_id: str) -> int:
        self.tournament(tournament_id)
        game_row = self.db.execute(
            "SELECT COALESCE(MAX(round_no), 0) AS n FROM games WHERE tournament_id=?",
            (tournament_id,),
        ).fetchone()
        bye_row = self.db.execute(
            "SELECT COALESCE(MAX(round_no), 0) AS n FROM byes WHERE tournament_id=?",
            (tournament_id,),
        ).fetchone()
        return max(int(game_row["n"]), int(bye_row["n"]))

    def swiss_round_complete(self, tournament_id: str, round_no: int) -> bool:
        rows = self.db.execute(
            "SELECT status FROM games WHERE tournament_id=? AND round_no=?",
            (tournament_id, round_no),
        ).fetchall()
        return bool(rows) and all(row["status"] == "completed" for row in rows)

    def add_swiss_round(
        self, tournament_id: str, round_no: int, pairings: Iterable[object],
        *, bye_value: float = 1.0,
    ) -> None:
        tournament = self.tournament(tournament_id)
        if tournament["format"] != TournamentFormat.SWISS.value:
            raise ValueError("Swiss rounds can only be added to a Swiss tournament")
        if isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1:
            raise ValueError("round_no must be a positive integer")
        if round_no > int(tournament["rounds"]):
            raise ValueError("round_no exceeds the tournament's configured rounds")
        bye_value = validate_bye_value(bye_value)

        rows = list(pairings)
        if not rows:
            raise ValueError("a Swiss round must contain at least one pairing")
        known_players = {row["player_id"] for row in self.players(tournament_id)}
        seen: set[str] = set()
        board_numbers: set[int] = set()
        games_to_insert = []
        byes_to_insert = []
        bye_points = {"U": float(bye_value), "F": 1.0, "H": 0.5, "Z": 0.0}
        for pairing in rows:
            board_no = getattr(pairing, "board_no", None)
            white_id = getattr(pairing, "white_id", None)
            black_id = getattr(pairing, "black_id", None)
            float_type = getattr(pairing, "float_type", None)
            violations = getattr(pairing, "violations", ())
            if isinstance(board_no, bool) or not isinstance(board_no, int) or board_no < 1:
                raise ValueError("Swiss pairing board numbers must be positive integers")
            if board_no in board_numbers:
                raise ValueError(f"duplicate Swiss board number: {board_no}")
            board_numbers.add(board_no)
            if not isinstance(white_id, str) or white_id not in known_players:
                raise ValueError(f"Swiss pairing has an unknown player: {white_id!r}")
            participants = [white_id]
            if black_id is not None:
                if not isinstance(black_id, str) or black_id not in known_players:
                    raise ValueError(f"Swiss pairing has an unknown player: {black_id!r}")
                if black_id == white_id:
                    raise ValueError("a player cannot play against itself")
                participants.append(black_id)
            if any(player_id in seen for player_id in participants):
                raise ValueError("a player appears more than once in the Swiss round")
            seen.update(participants)
            if float_type is not None and float_type not in {"up", "down", "none"}:
                raise ValueError(f"invalid float type: {float_type!r}")
            if not isinstance(violations, (list, tuple)) or not all(
                isinstance(value, str) for value in violations
            ):
                raise ValueError("pairing violations must be strings")
            violations_json = json.dumps(list(violations), ensure_ascii=False)
            if black_id is None:
                bye_type = getattr(pairing, "bye_type", None)
                if bye_type not in bye_points:
                    raise ValueError(f"invalid Swiss bye type: {bye_type!r}")
                byes_to_insert.append((
                    tournament_id, round_no, board_no, white_id, bye_type,
                    bye_points[bye_type], float_type, violations_json,
                ))
            else:
                games_to_insert.append((
                    tournament_id, round_no, board_no, white_id, black_id,
                    float_type, violations_json,
                ))

        if seen != known_players:
            raise ValueError(
                "Swiss round must pair every registered player exactly once; "
                f"missing={sorted(known_players - seen)}"
            )
        with self.db:
            latest = self.latest_swiss_round(tournament_id)
            if round_no != latest + 1:
                raise ValueError(
                    f"Swiss rounds must be added consecutively; expected {latest + 1}"
                )
            if latest and not self.swiss_round_complete(tournament_id, latest):
                raise ValueError("cannot add a Swiss round before the previous round is complete")
            self.db.executemany(
                """INSERT INTO games(
                       tournament_id, round_no, board_no, white_id, black_id,
                       status, float_type, violations_json
                   ) VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?)""",
                games_to_insert,
            )
            self.db.executemany(
                """INSERT INTO byes(
                       tournament_id, round_no, board_no, player_id, bye_type,
                       points, float_type, violations_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                byes_to_insert,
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
        self, game_id: int, *, pgn_path: str, stdout_path: str, stderr_path: str,
        randomize_colors: bool = False,
    ) -> dict:
        # Make the Armageddon color toss atomic with the game-start transition.
        # The caller requests a toss only when the previous attempt did not
        # use Armageddon clocks.
        swap_colors = randomize_colors and random.choice((False, True))
        with self.db:
            if swap_colors:
                cursor = self.db.execute(
                    """UPDATE games SET white_id=black_id, black_id=white_id,
                           status='running', result=NULL, termination=NULL,
                           started_at=CURRENT_TIMESTAMP, finished_at=NULL,
                           pgn_path=?, stdout_path=?, stderr_path=?
                       WHERE id=? AND status IN ('scheduled','interrupted')""",
                    (pgn_path, stdout_path, stderr_path, game_id),
                )
            else:
                cursor = self.db.execute(
                    """UPDATE games SET status='running', result=NULL, termination=NULL,
                           started_at=CURRENT_TIMESTAMP, finished_at=NULL,
                           pgn_path=?, stdout_path=?, stderr_path=?
                       WHERE id=? AND status IN ('scheduled','interrupted')""",
                    (pgn_path, stdout_path, stderr_path, game_id),
                )
            if cursor.rowcount != 1:
                raise RuntimeError(f"game {game_id} is not available to run")
            row = self.db.execute(
                "SELECT * FROM games WHERE id=?", (game_id,)
            ).fetchone()
            return dict(row)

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
                "byes": 0, "sonneborn_berger": 0.0,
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

        for bye in self.db.execute(
            "SELECT player_id, points FROM byes WHERE tournament_id=?",
            (tournament_id,),
        ):
            table[bye["player_id"]]["points"] += float(bye["points"])
            table[bye["player_id"]]["byes"] += 1

        # Each point scored against an opponent is weighted by that opponent's
        # final tournament score. Byes add points but have no opponent and
        # therefore do not contribute to Sonneborn-Berger.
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
