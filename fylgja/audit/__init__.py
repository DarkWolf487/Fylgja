from datetime import datetime, timezone
import json
import sqlite3


class AuditService:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def record(
        self,
        event_type: str,
        actor: str,
        action: str,
        target: str | None = None,
        result: str = "ok",
        metadata: dict | None = None,
    ) -> int:
        timestamp = datetime.now(timezone.utc).isoformat()
        metadata_json = json.dumps(metadata or {}, sort_keys=True)
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO audit_events
                   (timestamp, event_type, actor, action, target, result, metadata)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (timestamp, event_type, actor, action, target, result, metadata_json),
            )
            return int(cursor.lastrowid)

    def list(self, limit: int = 100) -> list[sqlite3.Row]:
        return list(
            self.connection.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?",
                (max(1, limit),),
            )
        )
