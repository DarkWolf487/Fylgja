from datetime import datetime, timezone
import sqlite3


class MemoryService:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def create_conversation(self, title: str | None = None) -> int:
        now = self._now()
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO conversations(title, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (title, now, now),
            )
            return int(cursor.lastrowid)

    def list_conversations(self) -> list[sqlite3.Row]:
        return list(
            self.connection.execute(
                "SELECT * FROM conversations ORDER BY updated_at DESC"
            )
        )

    def get_conversation(self, conversation_id: int) -> dict:
        conversation = self.connection.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if conversation is None:
            raise KeyError("Conversation not found")
        messages = list(
            self.connection.execute(
                "SELECT * FROM messages WHERE conversation_id = ? "
                "ORDER BY timestamp, id",
                (conversation_id,),
            )
        )
        return {"conversation": conversation, "messages": messages}

    def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        model_id: str | None = None,
    ) -> int:
        now = self._now()
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO messages
                   (conversation_id, role, content, timestamp, model_id)
                   VALUES (?, ?, ?, ?, ?)""",
                (conversation_id, role, content, now, model_id),
            )
            self.connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            return int(cursor.lastrowid)

    def create_memory(
        self, content: str, category: str = "general", source: str | None = None
    ) -> int:
        now = self._now()
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO memories
                   (content, category, source, created_at, updated_at, active)
                   VALUES (?, ?, ?, ?, ?, 1)""",
                (content, category, source, now, now),
            )
            return int(cursor.lastrowid)

    def update_memory(
        self,
        memory_id: int,
        content: str | None = None,
        category: str | None = None,
        active: bool | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list = []
        if content is not None:
            assignments.append("content = ?")
            values.append(content)
        if category is not None:
            assignments.append("category = ?")
            values.append(category)
        if active is not None:
            assignments.append("active = ?")
            values.append(1 if active else 0)
        if not assignments:
            return
        assignments.append("updated_at = ?")
        values.append(self._now())
        values.append(memory_id)
        with self.connection:
            self.connection.execute(
                f"UPDATE memories SET {', '.join(assignments)} WHERE id = ?",
                values,
            )

    def list_memories(self, active_only: bool = True) -> list[sqlite3.Row]:
        if active_only:
            return list(
                self.connection.execute(
                    "SELECT * FROM memories WHERE active = 1 ORDER BY updated_at DESC"
                )
            )
        return list(
            self.connection.execute(
                "SELECT * FROM memories ORDER BY updated_at DESC"
            )
        )

    def search(self, query: str, limit: int = 20) -> list[sqlite3.Row]:
        try:
            rows = list(
                self.connection.execute(
                    """SELECT m.* FROM memory_fts f
                       JOIN memories m ON m.id = f.rowid
                       WHERE memory_fts MATCH ? AND m.active = 1
                       ORDER BY bm25(memory_fts)
                       LIMIT ?""",
                    (query, max(1, limit)),
                )
            )
            if rows:
                return rows
        except sqlite3.DatabaseError:
            pass
        pattern = f"%{query.lower()}%"
        return list(
            self.connection.execute(
                """SELECT * FROM memories
                   WHERE active = 1 AND lower(content) LIKE ?
                   ORDER BY updated_at DESC LIMIT ?""",
                (pattern, max(1, limit)),
            )
        )
