import sqlite3
from fylgja.memory import MemoryService


class ChatService:
    def __init__(
        self,
        connection: sqlite3.Connection,
        memory: MemoryService,
        model_registry=None,
        active_model_id: str | None = None,
    ):
        self.connection = connection
        self.memory = memory
        self.model_registry = model_registry
        self.active_model_id = active_model_id

    def set_active_model(self, model_id: str | None) -> None:
        self.active_model_id = model_id

    def send(self, conversation_id: int, content: str) -> dict:
        self.memory.add_message(conversation_id, "user", content)
        if not self.active_model_id or self.model_registry is None:
            return {"ok": False, "error": "No compatible local model is active."}
        try:
            result = self.model_registry.generate(self.active_model_id, content)
        except Exception as exc:
            return {"ok": False, "error": f"Model generation failed: {exc}"}
        if result["ok"]:
            self.memory.add_message(
                conversation_id,
                "assistant",
                result["text"],
                self.active_model_id,
            )
        return result
