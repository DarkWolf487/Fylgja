from dataclasses import dataclass
import threading
import sqlite3
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1


@dataclass
class _ConnectionState:
    connection: sqlite3.Connection
    lock: Any
    owner_thread: int
    closed: bool = False


def _check_connection_owner(state: _ConnectionState) -> None:
    if state.closed:
        raise sqlite3.ProgrammingError("SQLite connection is closed")
    if state.owner_thread != threading.get_ident():
        raise sqlite3.ProgrammingError(
            "A thread-local SQLite connection was used by another thread"
        )


class _ManagedCursor:
    def __init__(self, state: _ConnectionState, cursor: sqlite3.Cursor):
        self._state = state
        self._cursor = cursor

    def fetchone(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return self._cursor.fetchone()

    def fetchmany(self, size: int | None = None):
        with self._state.lock:
            _check_connection_owner(self._state)
            if size is None:
                return self._cursor.fetchmany()
            return self._cursor.fetchmany(size)

    def fetchall(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return self._cursor.fetchall()

    def close(self) -> None:
        with self._state.lock:
            _check_connection_owner(self._state)
            self._cursor.close()

    def __iter__(self):
        return self

    def __next__(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return next(self._cursor)

    @property
    def lastrowid(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return self._cursor.lastrowid

    @property
    def rowcount(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return self._cursor.rowcount

    @property
    def description(self):
        with self._state.lock:
            _check_connection_owner(self._state)
            return self._cursor.description


class DatabaseConnection:
    """Thread-local SQLite connections with serialized connection lifecycle."""

    def __init__(self, database_path: Path):
        self.database_path = database_path
        self._local = threading.local()
        self._manager_lock = threading.RLock()
        self._connections: list[_ConnectionState] = []
        self._closed = False
        self._wal_initialized = False

    def _state(self) -> _ConnectionState:
        state = getattr(self._local, "state", None)
        if state is not None:
            if state.closed:
                raise sqlite3.ProgrammingError("SQLite connection is closed")
            return state

        with self._manager_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Database is closed")
            connection = sqlite3.connect(
                self.database_path,
                timeout=30,
                # Cross-thread access is limited to synchronized manager shutdown.
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 30000")
            if not self._wal_initialized:
                connection.execute("PRAGMA journal_mode = WAL")
                self._wal_initialized = True
            state = _ConnectionState(
                connection=connection,
                lock=threading.RLock(),
                owner_thread=threading.get_ident(),
            )
            self._connections.append(state)
            self._local.state = state
            self._local.transactions = []
            return state

    @staticmethod
    def _check_owner(state: _ConnectionState) -> None:
        _check_connection_owner(state)

    def execute(self, sql: str, parameters: Any = ()) -> _ManagedCursor:
        state = self._state()
        with state.lock:
            self._check_owner(state)
            cursor = state.connection.execute(sql, parameters)
            return _ManagedCursor(state, cursor)

    def executemany(self, sql: str, parameters) -> _ManagedCursor:
        state = self._state()
        with state.lock:
            self._check_owner(state)
            cursor = state.connection.executemany(sql, parameters)
            return _ManagedCursor(state, cursor)

    def executescript(self, sql_script: str) -> _ManagedCursor:
        state = self._state()
        with state.lock:
            self._check_owner(state)
            cursor = state.connection.executescript(sql_script)
            return _ManagedCursor(state, cursor)

    def __enter__(self):
        state = self._state()
        state.lock.acquire()
        try:
            self._check_owner(state)
            state.connection.__enter__()
            self._local.transactions.append(state)
        except Exception:
            state.lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        transactions = getattr(self._local, "transactions", [])
        if not transactions:
            raise RuntimeError("Database transaction context was not entered")
        state = transactions.pop()
        try:
            self._check_owner(state)
            return state.connection.__exit__(exc_type, exc_value, traceback)
        finally:
            state.lock.release()

    def close(self) -> None:
        with self._manager_lock:
            if self._closed:
                return
            self._closed = True
            states = list(self._connections)
        errors: list[Exception] = []
        for state in states:
            with state.lock:
                if state.closed:
                    continue
                state.closed = True
                try:
                    state.connection.close()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise sqlite3.ProgrammingError(
                f"Failed to close {len(errors)} SQLite connection(s)"
            ) from errors[0]


def connect(database_path: Path) -> DatabaseConnection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    return DatabaseConnection(database_path)


def migrate(connection: DatabaseConnection | sqlite3.Connection) -> list[str]:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    row = connection.execute(
        "SELECT MAX(version) AS version FROM schema_migrations"
    ).fetchone()
    current = int(row["version"] or 0)
    applied: list[str] = []
    if current >= SCHEMA_VERSION:
        return applied

    statements = [
        """CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            model_id TEXT,
            FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        )""",
        """CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            category TEXT NOT NULL,
            source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        )""",
        """CREATE TABLE IF NOT EXISTS model_registry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            model_id TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            file_location TEXT NOT NULL,
            file_type TEXT NOT NULL,
            size_bytes INTEGER,
            sha256 TEXT,
            compatibility TEXT NOT NULL,
            registered_at TEXT NOT NULL,
            last_used_at TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS development_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request TEXT NOT NULL,
            status TEXT NOT NULL,
            workspace TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            result TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS patches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            affected_files TEXT NOT NULL,
            diff TEXT NOT NULL,
            approval_state TEXT NOT NULL,
            integration_result TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES development_jobs(id) ON DELETE CASCADE
        )""",
        """CREATE TABLE IF NOT EXISTS execution_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER,
            command TEXT NOT NULL,
            working_directory TEXT NOT NULL,
            stdout TEXT,
            stderr TEXT,
            exit_code INTEGER,
            duration_seconds REAL,
            result TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES development_jobs(id) ON DELETE SET NULL
        )""",
        """CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT,
            result TEXT NOT NULL,
            metadata TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS vault_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            modified_at TEXT NOT NULL,
            governing INTEGER NOT NULL DEFAULT 0,
            current INTEGER NOT NULL DEFAULT 1,
            UNIQUE(document_id, revision)
        )""",
        """CREATE TABLE IF NOT EXISTS vault_auth (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            configured_at TEXT NOT NULL
        )""",
    ]
    with connection:
        for statement in statements:
            connection.execute(statement)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_conversation "
            "ON messages(conversation_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_active ON memories(active)"
        )
        try:
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts "
                "USING fts5(content, category, content='memories', content_rowid='id')"
            )
            connection.execute(
                """CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                   INSERT INTO memory_fts(rowid, content, category)
                   VALUES (new.id, new.content, new.category);
                   END"""
            )
            connection.execute(
                """CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                   INSERT INTO memory_fts(memory_fts, rowid, content, category)
                   VALUES ('delete', old.id, old.content, old.category);
                   END"""
            )
            connection.execute(
                """CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                   INSERT INTO memory_fts(memory_fts, rowid, content, category)
                   VALUES ('delete', old.id, old.content, old.category);
                   INSERT INTO memory_fts(rowid, content, category)
                   VALUES (new.id, new.content, new.category);
                   END"""
            )
        except sqlite3.DatabaseError:
            pass
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, datetime('now'))",
            (SCHEMA_VERSION,),
        )
    applied.append(f"v{SCHEMA_VERSION}")
    return applied
