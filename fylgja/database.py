import sqlite3
from pathlib import Path


SCHEMA_VERSION = 1


def connect(database_path: Path) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def migrate(connection: sqlite3.Connection) -> list[str]:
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
