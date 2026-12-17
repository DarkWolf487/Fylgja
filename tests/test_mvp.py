import errno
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
import struct
import sys
from types import SimpleNamespace
from unittest.mock import patch

from fylgja.audit import AuditService
from fylgja.chat import ChatService
from fylgja.core.context import ApplicationContext
from fylgja.database import connect, migrate
from fylgja.development import DevelopmentEngine, DevelopmentError
from fylgja.execution import ExecutionError, ExecutionRunner
from fylgja.gui.main_window import FylgjaWindow
from fylgja.memory import MemoryService
from fylgja.models import LlamaCppAdapter, ModelAdapterError, ModelRegistry
from fylgja.models.storage import ModelStorageError
from fylgja.vault import CreatorVault, VaultError


def write_minimal_gguf(path: Path, *, name: str | None = None) -> None:
    metadata = []
    if name is not None:
        key = b"general.name"
        value = name.encode("utf-8")
        metadata.append(
            struct.pack("<Q", len(key))
            + key
            + struct.pack("<I", 8)
            + struct.pack("<Q", len(value))
            + value
        )
    path.write_bytes(
        b"GGUF"
        + struct.pack("<IQQ", 3, 0, len(metadata))
        + b"".join(metadata)
    )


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


class ModelStorageTests(BaseTest):
    def test_default_storage_is_created_and_configurable_without_data_loss(self):
        self.assertTrue(self.ctx.model_storage.directory.is_dir())
        conversation_id = self.ctx.memory.create_conversation("Preserve")
        self.ctx.memory.add_message(conversation_id, "user", "keep chat")
        memory_id = self.ctx.memory.create_memory("keep memory")
        self.ctx.vault.setup_passphrase("storage preservation passphrase")
        self.ctx.vault.create_document(
            "The Creators Wishes.txt", "Creator-authored wishes", True
        )
        model = self.root / "Existing model.gguf"
        write_minimal_gguf(model)
        registered = self.ctx.models.register(str(model))
        config_path = self.ctx.config.data_dir / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["creator_setting"] = "preserve exactly"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        selected = self.root / "New Model Storage"
        self.ctx.set_model_storage_dir(selected)
        reopened = ApplicationContext(self.root / "data")
        try:
            self.assertTrue(
                reopened.vault.unlock("storage preservation passphrase")
            )
            self.assertTrue(selected.is_dir())
            self.assertEqual(reopened.model_storage.directory, selected.resolve())
            self.assertEqual(
                reopened.vault.read_document("The Creators Wishes.txt"),
                "Creator-authored wishes",
            )
            self.assertTrue(reopened.vault.is_governing("The Creators Wishes.txt"))
            self.assertEqual(
                reopened.memory.get_conversation(conversation_id)["messages"][0][
                    "content"
                ],
                "keep chat",
            )
            self.assertEqual(
                reopened.connection.execute(
                    "SELECT content FROM memories WHERE id = ?", (memory_id,)
                ).fetchone()["content"],
                "keep memory",
            )
            self.assertEqual(
                reopened.models.get(registered["model_id"])["file_location"],
                str(model.resolve()),
            )
            persisted = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["creator_setting"], "preserve exactly")
        finally:
            reopened.close()

    def test_copy_preserves_filename_and_original_for_large_model(self):
        source = self.root / "model with spaces.gguf"
        write_minimal_gguf(source, name="Large File Test")
        with source.open("ab") as stream:
            stream.write(b"x" * (2 * 1024 * 1024))

        result = self.ctx.model_storage.import_model(
            source, "copy", self.ctx.models.register
        )

        destination = Path(result["file_location"])
        self.assertEqual(destination.name, source.name)
        self.assertEqual(destination.parent, self.ctx.model_storage.directory)
        self.assertTrue(source.is_file())
        self.assertEqual(destination.read_bytes(), source.read_bytes())
        self.assertEqual(result["sha256"], self.ctx.models.sha256(destination))

    def test_move_verifies_copy_before_removing_original(self):
        source = self.root / "model to move.gguf"
        write_minimal_gguf(source, name="Move Test")
        expected = source.read_bytes()

        result = self.ctx.model_storage.import_model(
            source, "move", self.ctx.models.register
        )

        destination = Path(result["file_location"])
        self.assertFalse(source.exists())
        self.assertEqual(destination.name, "model to move.gguf")
        self.assertEqual(destination.read_bytes(), expected)
        self.assertEqual(
            self.ctx.models.get(result["model_id"])["file_location"],
            str(destination),
        )

    def test_cross_filesystem_move_uses_verified_copy(self):
        source = self.root / "cross device.gguf"
        write_minimal_gguf(source)
        with patch(
            "fylgja.models.storage.os.link",
            side_effect=OSError(errno.EXDEV, "cross-device link"),
        ):
            result = self.ctx.model_storage.import_model(
                source, "move", self.ctx.models.register
            )
        destination = Path(result["file_location"])
        self.assertFalse(source.exists())
        self.assertTrue(destination.is_file())
        self.assertEqual(
            self.ctx.models.sha256(destination),
            result["sha256"],
        )

    def test_register_in_place_and_refuse_overwrite(self):
        source = self.root / "Existing.gguf"
        write_minimal_gguf(source)
        result = self.ctx.model_storage.import_model(
            source, "register", self.ctx.models.register
        )
        self.assertEqual(Path(result["file_location"]), source.resolve())
        self.assertTrue(source.exists())

        collision_source = self.root / "collision" / source.name
        collision_source.parent.mkdir()
        write_minimal_gguf(collision_source, name="Different")
        existing = self.ctx.model_storage.directory / source.name
        existing.write_bytes(b"do not overwrite")
        with self.assertRaisesRegex(ModelStorageError, "already exists"):
            self.ctx.model_storage.import_model(
                collision_source, "copy", self.ctx.models.register
            )
        self.assertEqual(existing.read_bytes(), b"do not overwrite")
        self.assertTrue(collision_source.exists())

    def test_duplicate_content_does_not_leave_an_extra_copy(self):
        existing = self.root / "already registered.gguf"
        duplicate = self.root / "duplicate content.gguf"
        write_minimal_gguf(existing)
        duplicate.write_bytes(existing.read_bytes())
        self.ctx.models.register(str(existing))

        with self.assertRaisesRegex(ModelAdapterError, "already registered"):
            self.ctx.model_storage.import_model(
                duplicate, "copy", self.ctx.models.register
            )

        self.assertTrue(existing.exists())
        self.assertTrue(duplicate.exists())
        self.assertFalse(
            (self.ctx.model_storage.directory / duplicate.name).exists()
        )

    def test_invalid_gguf_copy_is_cleaned_and_original_retained(self):
        source = self.root / "invalid model.gguf"
        source.write_bytes(b"not a GGUF model")
        with self.assertRaises(ModelAdapterError):
            self.ctx.model_storage.import_model(
                source, "copy", self.ctx.models.register
            )
        self.assertTrue(source.exists())
        self.assertFalse((self.ctx.model_storage.directory / source.name).exists())

    def test_move_and_storage_reject_protected_locations(self):
        source = self.ctx.config.vault_dir / "protected.gguf"
        source.write_bytes(b"not used")
        with self.assertRaisesRegex(ModelStorageError, "protected"):
            self.ctx.model_storage.import_model(
                source, "move", self.ctx.models.register
            )
        protected_target = self.ctx.config.vault_dir / "models"
        with self.assertRaisesRegex(ModelStorageError, "must not overlap"):
            self.ctx.set_model_storage_dir(protected_target)
        self.assertFalse(protected_target.exists())

    def test_runtime_settings_persist_without_dropping_user_keys(self):
        config_path = self.ctx.config.data_dir / "config.json"
        values = json.loads(config_path.read_text(encoding="utf-8"))
        values["creator_setting"] = "untouched"
        config_path.write_text(json.dumps(values), encoding="utf-8")

        self.ctx.set_model_runtime_settings(
            context_size=4096,
            threads=3,
            gpu_layers=0,
            generation_limit=48,
            timeout_seconds=75,
        )
        reopened = ApplicationContext(self.root / "data")
        try:
            self.assertEqual(reopened.config.model_context_size, 4096)
            self.assertEqual(reopened.config.model_threads, 3)
            self.assertEqual(reopened.config.model_generation_limit, 48)
            self.assertEqual(reopened.config.model_timeout_seconds, 75)
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8"))[
                    "creator_setting"
                ],
                "untouched",
            )
        finally:
            reopened.close()

    def test_delete_requires_unchanged_unprotected_registered_file(self):
        source = self.root / "Delete.gguf"
        write_minimal_gguf(source)
        result = self.ctx.models.register(str(source))
        source.write_bytes(source.read_bytes() + b"changed")
        with self.assertRaisesRegex(ModelStorageError, "changed"):
            self.ctx.model_storage.delete_registered_file(
                result["model_id"], self.ctx.models
            )
        self.assertTrue(source.exists())
        self.assertIsNotNone(self.ctx.models.get(result["model_id"]))

    def test_confirmed_physical_delete_removes_file_and_registration(self):
        source = self.root / "delete me.gguf"
        write_minimal_gguf(source)
        registered = self.ctx.models.register(str(source))

        deleted_path = self.ctx.model_storage.delete_registered_file(
            registered["model_id"], self.ctx.models
        )

        self.assertEqual(deleted_path, str(source.resolve()))
        self.assertFalse(source.exists())
        self.assertIsNone(self.ctx.models.get(registered["model_id"]))
        event = self.ctx.connection.execute(
            "SELECT result FROM audit_events WHERE action = 'delete_file' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event["result"], "ok")


class ModelRegistryTests(BaseTest):
    def _create_fake_llama(self, name="fake-llama"):
        executable = self.root / name
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json\n"
            "import sys\n"
            "import time\n"
            "if '--help' in sys.argv:\n"
            " print(' -m, --model\\n -p, --prompt\\n -n, --n-predict\\n"
            " -c, --ctx-size\\n -t, --threads\\n -ngl, --n-gpu-layers\\n"
            " --simple-io\\n --no-display-prompt')\n"
            " raise SystemExit(0)\n"
            "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
            "if prompt == 'wait':\n"
            " print('inference started', flush=True)\n"
            " time.sleep(30)\n"
            "elif prompt == 'inspect':\n"
            " print(json.dumps(sys.argv[1:]))\n"
            "elif prompt != 'empty':\n"
            " print('short response', flush=True)\n",
            encoding="utf-8",
        )
        executable.chmod(0o700)
        return executable

    def test_register_supported_and_unsupported(self):
        model = self.root / "model.gguf"
        write_minimal_gguf(model, name="Test Metadata Model")
        metadata = self.ctx.models.register(str(model), "Test GGUF")
        self.assertEqual(metadata["file_type"], "GGUF")
        self.assertTrue(metadata["sha256"])
        self.assertEqual(metadata["name"], "Test Metadata Model")
        validation = self.ctx.models.validate(metadata["model_id"])
        self.assertEqual(validation["size_bytes"], model.stat().st_size)
        self.assertEqual(validation["sha256"], metadata["sha256"])

        unsupported = self.root / "model.bin"
        unsupported.write_bytes(b"not gguf")
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.register(str(unsupported))

    def test_registration_requires_an_absolute_path(self):
        model = self.root / "relative.gguf"
        write_minimal_gguf(model)
        with self.assertRaisesRegex(ModelAdapterError, "absolute"):
            self.ctx.models.register("relative.gguf")

    def test_validation_detects_changed_model_content(self):
        model = self.root / "changed.gguf"
        write_minimal_gguf(model, name="original")
        registered = self.ctx.models.register(str(model))
        write_minimal_gguf(model, name="modified")
        with self.assertRaisesRegex(ModelAdapterError, "hash has changed"):
            self.ctx.models.validate(registered["model_id"])

    def test_invalid_gguf_header_and_duplicate_registration(self):
        invalid = self.root / "invalid.gguf"
        invalid.write_bytes(b"not a gguf header")
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.register(str(invalid))

        model = self.root / "valid.gguf"
        write_minimal_gguf(model)
        self.ctx.models.register(str(model))
        with self.assertRaisesRegex(ModelAdapterError, "already registered"):
            self.ctx.models.register(str(model))

    def test_missing_and_moved_model(self):
        missing = self.root / "missing.gguf"
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.register(str(missing))

        model = self.root / "moved.gguf"
        write_minimal_gguf(model)
        metadata = self.ctx.models.register(str(model))
        model.unlink()
        with self.assertRaises(ModelAdapterError):
            self.ctx.models.load(metadata["model_id"])

    def test_registry_reset_preserves_non_model_records_and_files(self):
        conversation_id = self.ctx.memory.create_conversation("Preserve")
        self.ctx.memory.add_message(conversation_id, "user", "keep this")
        memory_id = self.ctx.memory.create_memory("keep this memory")
        self.ctx.vault.setup_passphrase("model reset vault phrase")
        self.ctx.vault.create_document("governing.txt", "keep creator content", True)
        auth_before = dict(self.ctx.vault._auth_row())
        audit_before = self.ctx.audit.list(1)[0]["id"]
        model = self.root / "retained.gguf"
        write_minimal_gguf(model)
        registered = self.ctx.models.register(str(model))
        self.ctx.models._metadata_cache[registered["model_id"]] = {"stale": True}
        self.ctx.config.active_model_id = registered["model_id"]
        self.ctx.config.llama_executable = "/old/runtime/llama-cli"
        self.ctx.models.adapter.executable = "/old/runtime/llama-cli"
        self.ctx.chat.set_active_model(registered["model_id"])
        config_path = self.ctx.config.data_dir / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["user_preference"] = "preserve this"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        removed = self.ctx.reset_model_registry()

        self.assertEqual(removed, 1)
        self.assertEqual(self.ctx.models.list(), [])
        self.assertTrue(model.is_file())
        self.assertIsNone(self.ctx.config.active_model_id)
        self.assertIsNone(self.ctx.config.llama_executable)
        self.assertIsNone(self.ctx.models.adapter.executable)
        self.assertIsNone(self.ctx.chat.active_model_id)
        self.assertEqual(self.ctx.models._metadata_cache, {})
        self.assertEqual(
            self.ctx.memory.get_conversation(conversation_id)["messages"][0]["content"],
            "keep this",
        )
        self.assertEqual(
            self.ctx.connection.execute(
                "SELECT content FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()["content"],
            "keep this memory",
        )
        self.assertEqual(self.ctx.vault.read_document("governing.txt"), "keep creator content")
        self.assertTrue(self.ctx.vault.is_governing("governing.txt"))
        self.assertEqual(dict(self.ctx.vault._auth_row()), auth_before)
        self.assertTrue(
            self.ctx.connection.execute(
                "SELECT 1 FROM audit_events WHERE id = ?", (audit_before,)
            ).fetchone()
        )
        config = json.loads(
            config_path.read_text(encoding="utf-8")
        )
        self.assertIsNone(config["active_model_id"])
        self.assertIsNone(config["llama_executable"])
        self.assertEqual(config["vault_lock_timeout_seconds"], 600)
        self.assertEqual(config["user_preference"], "preserve this")

    @unittest.skipUnless(os.name == "posix", "process cancellation test requires POSIX")
    def test_registry_reset_stops_active_inference(self):
        executable = self._create_fake_llama("local-llama-cli")
        model = self.root / "sleep.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(str(executable), timeout_seconds=30)
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))
        registry.load(registered["model_id"])
        results = []
        worker = threading.Thread(
            target=lambda: results.append(
                registry.generate(registered["model_id"], "wait")
            )
        )
        worker.start()
        deadline = time.monotonic() + 5
        while not adapter._active_processes and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(adapter._active_processes)

        self.assertEqual(registry.reset(), 1)
        worker.join(timeout=5)

        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("cancelled", results[0]["error"])
        self.assertFalse(adapter._active_processes)
        self.assertIsNone(adapter.executable)

    @unittest.skipUnless(os.name == "posix", "process timeout test requires POSIX")
    def test_inference_timeout_cleans_up_process(self):
        executable = self._create_fake_llama("slow-llama-cli")
        model = self.root / "timeout.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(str(executable), timeout_seconds=1)
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))
        registry.load(registered["model_id"])

        result = registry.generate(registered["model_id"], "wait")

        self.assertFalse(result["ok"])
        self.assertIn("timed out", result["error"])
        self.assertFalse(adapter._active_processes)

    def test_load_runs_short_inference_and_records_metrics(self):
        executable = self._create_fake_llama()
        model = self.root / "probe.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(str(executable), timeout_seconds=5)
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))

        loaded = registry.load(registered["model_id"])

        self.assertEqual(loaded["model_id"], registered["model_id"])
        self.assertEqual(registry.active_model_id, registered["model_id"])
        self.assertGreater(
            adapter.last_generation_metrics["output_characters"], 0
        )
        event = self.ctx.connection.execute(
            "SELECT metadata FROM audit_events WHERE action = 'load' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(event)

    def test_load_fails_when_runtime_generates_no_output(self):
        executable = self._create_fake_llama()
        script = executable.read_text(encoding="utf-8").replace(
            "prompt != 'empty'",
            "prompt not in ('empty', 'Reply with a short greeting.')",
        )
        executable.write_text(script, encoding="utf-8")
        model = self.root / "empty-output.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(str(executable), timeout_seconds=5)
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))

        with self.assertRaisesRegex(ModelAdapterError, "produced no output"):
            registry.load(registered["model_id"])
        self.assertIsNone(registry.active_model_id)

    def test_runtime_arguments_follow_configuration(self):
        executable = self._create_fake_llama()
        model = self.root / "runtime-options.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(
            str(executable),
            timeout_seconds=5,
            context_size=1536,
            threads=2,
            generation_limit=12,
        )
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))
        adapter.load(registered)

        result = json.loads(adapter.generate("inspect", registered))

        self.assertIn("-c", result)
        self.assertIn("1536", result)
        self.assertIn("-t", result)
        self.assertIn("2", result)
        self.assertIn("-n", result)
        self.assertIn("12", result)

    def test_context_overflow_is_actionable(self):
        executable = self.root / "context-cli"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "if '--help' in sys.argv:\n"
            " print(' -m, --model\\n -p, --prompt\\n -n, --n-predict')\n"
            " raise SystemExit(0)\n"
            "print('context size exceeded', file=sys.stderr)\n"
            "raise SystemExit(1)\n",
            encoding="utf-8",
        )
        executable.chmod(0o700)
        model = self.root / "context.gguf"
        write_minimal_gguf(model)
        adapter = LlamaCppAdapter(str(executable), timeout_seconds=5)
        registry = ModelRegistry(self.ctx.connection, self.ctx.audit, adapter)
        registered = registry.register(str(model))

        with self.assertRaisesRegex(ModelAdapterError, "context overflow"):
            registry.load(registered["model_id"])


class ModelGuiTests(BaseTest):
    def test_empty_model_mode_keeps_non_inference_sections_available(self):
        window = FylgjaWindow(self.ctx)
        try:
            window.root.withdraw()
            window.root.update()
            self.assertEqual(self.ctx.models.list(), [])
            self.assertIn("No models installed.", window.model_status_var.get())
            self.assertEqual(str(window.send_chat_button["state"]), "disabled")
            self.assertEqual(str(window.load_model_button["state"]), "disabled")
            self.assertEqual(str(window.validate_model_button["state"]), "disabled")
            self.assertTrue(window.context.vault.root.is_dir())
            self.assertTrue(window.model_storage_entry.get())
            self.assertGreater(window.notebook.index("end"), 4)
        finally:
            window.close()

    def test_model_operations_run_off_the_gui_thread(self):
        window = FylgjaWindow(self.ctx)
        started = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        ui_thread_id = threading.get_ident()
        delivered = []

        def operation():
            started.set()
            if not release.wait(5):
                raise TimeoutError("test release was not signaled")
            return "finished"

        def report(result):
            delivered.append((threading.get_ident(), result))
            completed.set()
            return "complete", False

        try:
            window.root.withdraw()
            with patch("fylgja.gui.main_window.messagebox.showinfo"):
                window._start_model_operation("Test operation", operation, report)
                self.assertTrue(started.wait(2))
                began = time.monotonic()
                window.root.update()
                self.assertLess(time.monotonic() - began, 1)
                release.set()
                deadline = time.monotonic() + 3
                while not completed.is_set() and time.monotonic() < deadline:
                    window.root.update()
                    time.sleep(0.01)
                self.assertTrue(completed.is_set())
                self.assertEqual(delivered, [(ui_thread_id, "finished")])
        finally:
            release.set()
            window.close()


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
