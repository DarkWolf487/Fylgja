import json
import os
from pathlib import Path
import queue
import sqlite3
import socket
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

from fylgja.audit import AuditService
from fylgja.chat import ChatService
from fylgja.core.context import ApplicationContext
from fylgja.database import connect, migrate
from fylgja.development import DevelopmentEngine, DevelopmentError
from fylgja.execution import ExecutionError, ExecutionRunner
from fylgja.gui.main_window import FylgjaWindow
from fylgja.memory import MemoryService
from fylgja.models import LlamaCppAdapter, ModelAdapterError, ModelRegistry
from fylgja.vault import CreatorVault, VaultError


class BaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ctx = ApplicationContext(self.root / "data")

    def tearDown(self):
        self.ctx.close()
        self.temp.cleanup()


class StartupDatabaseTests(BaseTest):
    def test_startup_and_restart(self):
        self.assertEqual(self.ctx.status()["database"], "READY")
        self.assertEqual(self.ctx.status()["model"], "NONE")
        conversation_id = self.ctx.memory.create_conversation("Persistent")
        self.ctx.memory.add_message(conversation_id, "user", "hello")
        self.ctx.close()

        reopened = ApplicationContext(self.root / "data")
        try:
            conversation = reopened.memory.get_conversation(conversation_id)
            self.assertEqual(conversation["messages"][0]["content"], "hello")
            self.assertEqual(
                reopened.connection.execute("PRAGMA integrity_check").fetchone()[0],
                "ok",
            )
        finally:
            reopened.close()

    def test_migration_is_idempotent(self):
        count = len(migrate(self.ctx.connection))
        self.assertEqual(count, 0)


class VaultTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.vault = self.ctx.vault
        self.vault.setup_passphrase("correct horse battery")

    def test_vault_crud_and_governance(self):
        self.vault.create_document("The Creators Wishes.txt", "seed", True)
        self.assertTrue(self.vault.is_governing("The Creators Wishes.txt"))
        self.vault.set_governing("The Creators Wishes.txt", False)
        self.assertFalse(self.vault.is_governing("The Creators Wishes.txt"))
        self.vault.set_governing("The Creators Wishes.txt", True)
        self.vault.save_document("The Creators Wishes.txt", "new wishes")
        self.vault.rename_document("The Creators Wishes.txt", "Wishes.txt")
        self.assertEqual(self.vault.read_document("Wishes.txt"), "new wishes")
        self.vault.delete_document("Wishes.txt")
        self.assertEqual(self.vault.list_documents(), [])

    def test_vault_import(self):
        source = self.root / "source.txt"
        source.write_text("imported", encoding="utf-8")
        name = self.vault.import_document(source)
        self.assertEqual(self.vault.read_document(name), "imported")

    def test_locked_and_traversal_rejection(self):
        self.vault.lock()
        with self.assertRaises(VaultError):
            self.vault.create_document("locked.txt")
        self.vault.unlock("correct horse battery")
        with self.assertRaises(VaultError):
            self.vault.create_document("../escape.txt")
        with self.assertRaises(VaultError):
            self.vault.create_document(r"..\escape.txt")

    def test_symlink_rejection(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        target = self.vault.root / "linked.txt"
        target.symlink_to(outside)
        with self.assertRaises(VaultError):
            self.vault.read_document("linked.txt")

    def test_integrity_unexpected_modification(self):
        self.vault.create_document("policy.txt", "original", True)
        path = self.vault.root / "policy.txt"
        path.write_text("tampered", encoding="utf-8")
        with self.assertRaises(VaultError):
            self.vault.read_document("policy.txt")
        with self.assertRaises(VaultError):
            self.vault.save_document("policy.txt", "replacement")
        ok, failures = self.vault.verify_integrity()
        self.assertFalse(ok)
        self.assertIn("policy.txt", failures)

    def test_password_not_in_audit(self):
        passphrase = "correct horse battery"
        rows = self.ctx.audit.list(100)
        serialized = "\n".join(str(dict(row)) for row in rows)
        self.assertNotIn(passphrase, serialized)
        auth = self.ctx.vault._auth_row()
        self.assertNotIn(passphrase, auth["password_hash"])
        self.assertNotIn(passphrase, auth["salt"])

    def test_revision_history_and_integrity_after_edit(self):
        self.vault.create_document("notes.txt", "first")
        self.vault.save_document("notes.txt", "second")
        revisions = list(
            self.ctx.connection.execute(
                """SELECT revision, sha256, current FROM vault_revisions
                   WHERE document_id = ? ORDER BY revision""",
                ("notes.txt",),
            )
        )
        self.assertEqual([row["revision"] for row in revisions], [1, 2])
        self.assertEqual([row["current"] for row in revisions], [0, 1])
        self.assertTrue(self.vault.verify_integrity()[0])

    def test_vault_files_have_private_permissions(self):
        if os.name != "posix":
            self.skipTest("POSIX permission modes are unavailable")
        self.vault.create_document("private.txt", "private")
        self.assertEqual(self.vault.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(
            (self.vault.root / "private.txt").stat().st_mode & 0o777,
            0o600,
        )

    def test_expired_unlock_rejects_writes(self):
        self.vault._unlocked_until = time.monotonic() - 1
        self.assertEqual(self.vault.state, "LOCKED")
        with self.assertRaises(VaultError):
            self.vault.create_document("expired.txt")


class VaultIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_vault_cannot_overlap_development_workspace(self):
        data_dir = self.root / "data"
        data_dir.mkdir()
        config = {
            "data_dir": str(data_dir),
            "vault_dir": str(data_dir / "development" / "vault"),
            "workspace_dir": str(data_dir / "development"),
            "database_path": str(data_dir / "fylgja.db"),
        }
        (data_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must be separate"):
            ApplicationContext(data_dir)


class ThreadedDatabaseTests(BaseTest):
    def _run_workers(self, count, operation):
        errors = []
        errors_lock = threading.Lock()

        def run(index):
            try:
                operation(index)
            except Exception as exc:
                with errors_lock:
                    errors.append(exc)

        workers = [
            threading.Thread(target=run, args=(index,))
            for index in range(count)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])

    def test_background_memory_and_audit_writes(self):
        conversation_id = self.ctx.memory.create_conversation("Threaded")

        def write(index):
            self.ctx.memory.create_memory(f"worker memory {index}", "test")
            self.ctx.memory.add_message(conversation_id, "user", f"message {index}")
            self.ctx.audit.record("test", "worker", "write", str(index), "ok")

        self._run_workers(8, write)
        self.assertEqual(len(self.ctx.memory.get_conversation(conversation_id)["messages"]), 8)
        self.assertEqual(len(self.ctx.memory.list_memories()), 8)
        events = self.ctx.audit.list(100)
        self.assertEqual(sum(row["actor"] == "worker" for row in events), 8)

    def test_concurrent_chat_persists_both_messages_and_audit(self):
        conversation_id = self.ctx.memory.create_conversation("Concurrent")
        barrier = threading.Barrier(8)

        class LocalTestModel:
            def generate(inner_self, prompt, metadata):
                self.ctx.audit.record("model", "worker", "generate", prompt, "ok")
                return {"ok": True, "text": f"reply:{prompt}"}

        self.ctx.chat.active_model_id = "local-test"
        self.ctx.chat.model_registry = LocalTestModel()
        results = []
        results_lock = threading.Lock()

        def send(index):
            barrier.wait(timeout=5)
            result = self.ctx.chat.send(conversation_id, f"prompt-{index}")
            with results_lock:
                results.append(result)

        self._run_workers(8, send)
        self.assertEqual(sum(result["ok"] for result in results), 8)
        messages = self.ctx.memory.get_conversation(conversation_id)["messages"]
        self.assertEqual(sum(row["role"] == "user" for row in messages), 8)
        self.assertEqual(sum(row["role"] == "assistant" for row in messages), 8)
        self.assertEqual(
            self.ctx.connection.execute(
                "SELECT COUNT(*) FROM audit_events WHERE action = 'generate'"
            ).fetchone()[0],
            8,
        )

    def test_background_memory_survives_restart(self):
        conversation_id = self.ctx.memory.create_conversation("Restart worker")
        self._run_workers(
            1,
            lambda _index: (
                self.ctx.memory.create_memory("persistent worker memory", "test"),
                self.ctx.memory.add_message(
                    conversation_id, "user", "persistent worker message"
                ),
            ),
        )
        self.ctx.close()
        reopened = ApplicationContext(self.root / "data")
        try:
            self.assertEqual(
                reopened.memory.get_conversation(conversation_id)["messages"][0][
                    "content"
                ],
                "persistent worker message",
            )
            self.assertEqual(
                reopened.memory.search("persistent worker")[0]["content"],
                "persistent worker memory",
            )
        finally:
            reopened.close()

    def test_transaction_rolls_back_after_exception(self):
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with self.ctx.connection:
                self.ctx.connection.execute(
                    "INSERT INTO memories(content, category, created_at, updated_at) "
                    "VALUES (?, ?, datetime('now'), datetime('now'))",
                    ("must rollback", "test"),
                )
                raise RuntimeError("rollback")
        self.assertEqual(
            self.ctx.connection.execute(
                "SELECT COUNT(*) FROM memories WHERE content = ?",
                ("must rollback",),
            ).fetchone()[0],
            0,
        )

    def test_sqlite_cursor_cannot_escape_its_thread(self):
        cursor = self.ctx.connection.execute("SELECT 1")
        errors = []

        def fetch_from_other_thread():
            try:
                cursor.fetchone()
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=fetch_from_other_thread)
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], sqlite3.ProgrammingError)

    def test_vault_revision_metadata_written_from_worker(self):
        self.ctx.vault.setup_passphrase("threaded vault test passphrase")
        errors = []

        def create_document():
            try:
                self.ctx.vault.create_document("worker-vault.txt", "worker content")
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=create_document)
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(self.ctx.vault.verify_integrity()[0])
        revision = self.ctx.connection.execute(
            "SELECT sha256, current FROM vault_revisions WHERE document_id = ?",
            ("worker-vault.txt",),
        ).fetchone()
        self.assertEqual(revision["current"], 1)

    def test_gui_worker_exception_is_delivered_on_main_thread(self):
        class BrokenChat:
            @staticmethod
            def send(conversation_id, content):
                raise RuntimeError("database worker failure")

        window = FylgjaWindow.__new__(FylgjaWindow)
        window.context = SimpleNamespace(chat=BrokenChat())
        window._chat_results = queue.Queue()
        window._chat_workers = set()
        window._chat_workers_lock = threading.Lock()
        window._closing = True
        ui_thread = threading.get_ident()
        delivered = []
        window.finish_chat = lambda result: delivered.append(
            (threading.get_ident(), result)
        )
        worker = threading.Thread(
            target=window._run_chat_worker,
            args=(1, "hello"),
        )
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        window.root = SimpleNamespace(
            after=lambda *args: self.fail("closed GUI should not reschedule polling")
        )
        window._drain_chat_results()
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0][0], ui_thread)
        self.assertFalse(delivered[0][1]["ok"])
        self.assertIn("database worker failure", delivered[0][1]["error"])


class MemoryChatTests(BaseTest):
    def test_conversation_persistence_and_no_model(self):
        conversation_id = self.ctx.memory.create_conversation("Chat")
        result = self.ctx.chat.send(conversation_id, "hello")
        self.assertFalse(result["ok"])
        data = self.ctx.memory.get_conversation(conversation_id)
        self.assertEqual(data["messages"][0]["role"], "user")

    def test_memory_update_search_and_deactivation(self):
        memory_id = self.ctx.memory.create_memory(
            "DarkWolf prefers local-first software",
            "preferences",
        )
        rows = self.ctx.memory.search("local-first")
        self.assertTrue(any(row["id"] == memory_id for row in rows))
        self.ctx.memory.update_memory(memory_id, active=False)
        self.assertFalse(
            any(row["id"] == memory_id for row in self.ctx.memory.list_memories())
        )


class ModelRegistryTests(BaseTest):
    def test_register_supported_and_unsupported(self):
        model = self.root / "model.gguf"
        model.write_bytes(b"\x00\x01GGUF")
        metadata = self.ctx.models.register(str(model), "Test GGUF")
        self.assertEqual(metadata["file_type"], "GGUF")
        self.assertTrue(metadata["sha256"])

        unsupported = self.root / "model.bin"
        unsupported.write_bytes(b"not gguf")
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.register(str(unsupported))

    def test_missing_and_moved_model(self):
        missing = self.root / "missing.gguf"
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.register(str(missing))

        model = self.root / "moved.gguf"
        model.write_bytes(b"GGUF")
        metadata = self.ctx.models.register(str(model))
        model.unlink()
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.load(metadata["model_id"])


class ExecutionTests(BaseTest):
    def test_stdout_stderr_nonzero_and_timeout(self):
        runner = ExecutionRunner(
            self.ctx.connection,
            self.ctx.audit,
            30,
            [self.ctx.config.vault_dir],
        )
        stdout = runner.execute(
            ["python3", "-c", "print('hello')"],
            self.root,
        )
        self.assertTrue(stdout["ok"])
        self.assertIn("hello", stdout["stdout"])

        stderr = runner.execute(
            ["python3", "-c", "import sys; print('bad', file=sys.stderr); raise SystemExit(4)"],
            self.root,
        )
        self.assertFalse(stderr["ok"])
        self.assertEqual(stderr["exit_code"], 4)
        self.assertIn("bad", stderr["stderr"])

        timeout = runner.execute(
            ["python3", "-c", "import time; time.sleep(1)"],
            self.root,
            timeout_seconds=0.1,
        )
        self.assertEqual(timeout["result"], "timeout")

    def test_dangerous_command_and_workspace_enforcement(self):
        runner = ExecutionRunner(
            self.ctx.connection,
            self.ctx.audit,
            30,
            [self.ctx.config.vault_dir],
        )
        with self.assertRaises(ExecutionError):
            runner.execute(["sudo", "true"], self.root)
        with self.assertRaises(ExecutionError):
            runner.execute(["cat", "/etc/passwd"], self.root)


class DevelopmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = connect(self.root / "test.db")
        migrate(self.db)
        self.audit = AuditService(self.db)
        self.runner = ExecutionRunner(
            self.db,
            self.audit,
            30,
            [self.root / "vault"],
        )
        self.production = self.root / "production"
        self.production.mkdir()
        self.engine = DevelopmentEngine(
            self.db,
            self.audit,
            self.runner,
            self.root / "workspace",
            self.production,
        )

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_rejection_leaves_production_unchanged(self):
        job = self.engine.create_job("Add a safe file")
        patch = self.engine.prepare_candidate(job["job"]["id"], "safe.txt", "safe")
        self.engine.reject_patch(patch["id"])
        self.assertFalse((self.production / "safe.txt").exists())

    def test_approval_integration_and_checkpoint(self):
        (self.production / "existing.txt").write_text("old", encoding="utf-8")
        job = self.engine.create_job("Update existing file")
        patch = self.engine.prepare_candidate(
            job["job"]["id"], "existing.txt", "new"
        )
        self.engine.approve_patch(patch["id"])
        result = self.engine.integrate(patch["id"])
        self.assertTrue(result["ok"])
        self.assertEqual(
            (self.production / "existing.txt").read_text(encoding="utf-8"),
            "new",
        )
        self.assertTrue(Path(result["checkpoint"]).joinpath("manifest.json").is_file())

    def test_failed_validation_rolls_back(self):
        (self.production / "existing.txt").write_text("old", encoding="utf-8")
        job = self.engine.create_job("Rollback test")
        patch = self.engine.prepare_candidate(
            job["job"]["id"], "existing.txt", "new"
        )
        self.engine.approve_patch(patch["id"])
        result = self.engine.integrate(
            patch["id"],
            ["python3", "-c", "raise SystemExit(9)"],
        )
        self.assertTrue(result["rolled_back"])
        self.assertEqual(
            (self.production / "existing.txt").read_text(encoding="utf-8"),
            "old",
        )

    def test_path_traversal_is_rejected(self):
        job = self.engine.create_job("Bad path")
        with self.assertRaises(DevelopmentError):
            self.engine.prepare_candidate(job["job"]["id"], "../escape.txt", "bad")


class AuditOfflineTests(BaseTest):
    def test_significant_events_persist(self):
        self.ctx.audit.record("test", "unit-test", "record", "target", "ok")
        events = self.ctx.audit.list(10)
        self.assertTrue(events)

    def test_core_functions_with_socket_disabled(self):
        original = socket.socket
        socket.socket = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("network disabled")
        )
        try:
            conversation_id = self.ctx.memory.create_conversation("Offline")
            self.ctx.memory.create_memory("Offline memory", "test")
            self.ctx.memory.add_message(conversation_id, "user", "hello")
            self.assertEqual(
                self.ctx.memory.search("Offline")[0]["content"],
                "Offline memory",
            )
        finally:
            socket.socket = original


if __name__ == "__main__":
    unittest.main()
