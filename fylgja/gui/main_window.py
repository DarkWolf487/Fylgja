import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from fylgja.config import save_config


class FylgjaWindow:
    def __init__(self, context):
        self.context = context
        self._chat_results = queue.Queue()
        self._chat_workers: set[threading.Thread] = set()
        self._chat_workers_lock = threading.Lock()
        self._closing = False
        self.root = tk.Tk()
        self.root.title("Fylgja")
        self.root.geometry("1100x720")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.status_var = tk.StringVar()
        ttk.Label(
            self.root,
            textvariable=self.status_var,
            anchor="w",
            padding=(8, 6),
            relief="groove",
        ).pack(fill="x")

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)
        self._build_chat()
        self._build_models()
        self._build_memory()
        self._build_development()
        self._build_vault()
        self._build_status()
        self.refresh_status()
        self.root.after(25, self._drain_chat_results)

    def run(self):
        self.root.mainloop()

    def close(self):
        self._closing = True
        with self._chat_workers_lock:
            active_workers = [
                worker for worker in self._chat_workers if worker.is_alive()
            ]
        if active_workers:
            self.root.after(50, self.close)
            return
        self.context.close()
        self.root.destroy()

    def refresh_status(self):
        status = self.context.status()
        self.status_var.set(
            "Fylgja | "
            f"Creator Vault: {status['vault']} | "
            f"Database: {status['database']} | "
            f"Local Model: {status['model']} | "
            f"Development Engine: {status['development']} | "
            f"Status: {status['status']}"
        )

    def _build_chat(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Chat")
        left = ttk.Frame(tab, width=220)
        left.pack(side="left", fill="y")
        right = ttk.Frame(tab)
        right.pack(side="right", fill="both", expand=True)
        ttk.Button(left, text="New conversation", command=self.new_conversation).pack(
            fill="x", padx=6, pady=6
        )
        self.conversations = tk.Listbox(left)
        self.conversations.pack(fill="both", expand=True, padx=6, pady=6)
        self.conversations.bind("<<ListboxSelect>>", self.open_conversation)
        self.chat_view = tk.Text(right, state="disabled", wrap="word")
        self.chat_view.pack(fill="both", expand=True, padx=6, pady=6)
        entry = ttk.Frame(right)
        entry.pack(fill="x", padx=6, pady=6)
        self.chat_input = ttk.Entry(entry)
        self.chat_input.pack(side="left", fill="x", expand=True)
        self.chat_input.bind("<Return>", lambda event: self.send_chat())
        ttk.Button(entry, text="Send", command=self.send_chat).pack(
            side="right", padx=(6, 0)
        )
        self.chat_conversation_id = None
        self.refresh_conversations()

    def refresh_conversations(self):
        self.conversations.delete(0, tk.END)
        for row in self.context.memory.list_conversations():
            title = row["title"] or f"Conversation {row['id']}"
            self.conversations.insert(tk.END, f"{row['id']}: {title}")

    def new_conversation(self):
        self.chat_conversation_id = self.context.memory.create_conversation(
            "New conversation"
        )
        self.chat_view.config(state="normal")
        self.chat_view.delete("1.0", tk.END)
        self.chat_view.config(state="disabled")
        self.refresh_conversations()

    def open_conversation(self, event=None):
        selection = self.conversations.curselection()
        if not selection:
            return
        conversation_id = int(
            self.conversations.get(selection[0]).split(":", 1)[0]
        )
        self.chat_conversation_id = conversation_id
        data = self.context.memory.get_conversation(conversation_id)
        self.chat_view.config(state="normal")
        self.chat_view.delete("1.0", tk.END)
        for message in data["messages"]:
            label = "Creator" if message["role"] == "user" else "Fylgja"
            self.chat_view.insert(tk.END, f"{label}: {message['content']}\n\n")
        self.chat_view.config(state="disabled")

    def send_chat(self):
        if self._closing:
            return
        content = self.chat_input.get().strip()
        if not content:
            return
        if self.chat_conversation_id is None:
            self.new_conversation()
        conversation_id = self.chat_conversation_id
        self.chat_input.delete(0, tk.END)
        self.chat_view.config(state="normal")
        self.chat_view.insert(tk.END, f"Creator: {content}\n\n")
        self.chat_view.config(state="disabled")

        worker = threading.Thread(
            target=self._run_chat_worker,
            args=(conversation_id, content),
            daemon=True,
        )
        with self._chat_workers_lock:
            self._chat_workers.add(worker)
        try:
            worker.start()
        except RuntimeError as exc:
            with self._chat_workers_lock:
                self._chat_workers.discard(worker)
            self.finish_chat({"ok": False, "error": f"Chat worker failed: {exc}"})

    def _run_chat_worker(self, conversation_id: int, content: str) -> None:
        try:
            result = self.context.chat.send(conversation_id, content)
            if not isinstance(result, dict):
                raise TypeError("Chat service returned an invalid result")
        except Exception as exc:
            result = {"ok": False, "error": f"Chat request failed: {exc}"}
        self._chat_results.put(result)
        with self._chat_workers_lock:
            self._chat_workers.discard(threading.current_thread())

    def _drain_chat_results(self) -> None:
        while True:
            try:
                result = self._chat_results.get_nowait()
            except queue.Empty:
                break
            self.finish_chat(result)
        if not self._closing:
            self.root.after(25, self._drain_chat_results)

    def finish_chat(self, result):
        self.chat_view.config(state="normal")
        if result["ok"]:
            self.chat_view.insert(tk.END, f"Fylgja: {result['text']}\n\n")
        else:
            self.chat_view.insert(tk.END, f"Error: {result['error']}\n\n")
        self.chat_view.see(tk.END)
        self.chat_view.config(state="disabled")
        self.refresh_status()

    def _build_models(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Models")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", padx=8, pady=8)
        ttk.Button(controls, text="Register .gguf", command=self.register_model).pack(
            side="left"
        )
        ttk.Button(controls, text="Load selected", command=self.load_model).pack(
            side="left", padx=6
        )
        ttk.Button(controls, text="Unload", command=self.unload_model).pack(side="left")
        ttk.Button(
            controls,
            text="Reset registry",
            command=self.reset_model_registry,
        ).pack(side="left", padx=6)
        self.model_list = tk.Listbox(tab)
        self.model_list.pack(fill="both", expand=True, padx=8, pady=8)
        self.model_drop_hint = ttk.Label(
            tab,
            text="Use Register .gguf to select a local model.",
            anchor="center",
            relief="groove",
            padding=8,
        )
        self.model_drop_hint.pack(fill="x", padx=8, pady=(0, 8))
        self._enable_model_file_drop()
        self.refresh_models()

    def _enable_model_file_drop(self):
        try:
            self.root.tk.call("package", "require", "tkdnd")
            self.root.tk.call(
                "tkdnd::drop_target", "register", self.model_drop_hint, "DND_Files"
            )
        except tk.TclError:
            self.model_drop_hint.configure(
                text="Drag-and-drop support is unavailable; use Register .gguf."
            )
            return
        self.model_drop_hint.configure(text="Drop one or more .gguf files here.")
        self.model_drop_hint.bind("<<Drop>>", self._drop_model_files)

    def _drop_model_files(self, event):
        try:
            paths = self.root.tk.splitlist(event.data)
        except tk.TclError as exc:
            messagebox.showerror("Model import failed", str(exc))
            return "break"
        self._register_model_files(paths)
        return "break"

    def _register_model_files(self, paths):
        errors = []
        imported = 0
        for path in paths:
            try:
                self.context.models.register(path)
                imported += 1
            except Exception as exc:
                errors.append(f"{path}: {exc}")
        self.refresh_models()
        if errors:
            messagebox.showerror(
                "Model import failed",
                "\n".join(errors),
            )
        elif imported:
            messagebox.showinfo(
                "Model import complete",
                f"Registered {imported} local GGUF model(s).",
            )

    def refresh_models(self):
        self.model_list.delete(0, tk.END)
        for row in self.context.models.list():
            self.model_list.insert(
                tk.END,
                f"{row['model_id'][:12]} | {row['display_name']} | "
                f"{row['compatibility']} | {row['file_location']}",
            )

    def register_model(self):
        path = filedialog.askopenfilename(
            title="Select a GGUF model",
            filetypes=[("GGUF model", "*.gguf"), ("All files", "*")],
        )
        if not path:
            return
        try:
            metadata = self.context.models.register(path)
            messagebox.showinfo(
                "Model registered",
                f"{metadata['display_name']}\n"
                f"Compatibility: {metadata['compatibility']}",
            )
        except Exception as exc:
            messagebox.showerror("Model registration failed", str(exc))
        self.refresh_models()

    def load_model(self):
        selection = self.model_list.curselection()
        if not selection:
            messagebox.showerror("No model selected", "Select a registered model")
            return
        row = self.context.models.list()[selection[0]]
        try:
            self.context.models.load(row["model_id"])
            self.context.config.active_model_id = row["model_id"]
            save_config(self.context.config)
            self.context.chat.set_active_model(row["model_id"])
        except Exception as exc:
            messagebox.showerror("Model load failed", str(exc))
        self.refresh_status()

    def unload_model(self):
        self.context.models.unload()
        self.context.config.active_model_id = None
        save_config(self.context.config)
        self.context.chat.set_active_model(None)
        self.refresh_status()

    def reset_model_registry(self):
        if not messagebox.askyesno(
            "Reset model registry",
            "Remove all registered models and clear model runtime settings? "
            "GGUF files on disk will not be deleted.",
        ):
            return
        try:
            removed = self.context.reset_model_registry()
        except Exception as exc:
            messagebox.showerror("Model registry reset failed", str(exc))
            self.refresh_models()
            return
        self.model_list.selection_clear(0, tk.END)
        self.refresh_models()
        self.refresh_status()
        messagebox.showinfo(
            "Model registry reset",
            f"Removed {removed} model registration(s). GGUF files were not deleted.",
        )

    def _build_memory(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Memory")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", padx=8, pady=8)
        ttk.Label(controls, text="Search:").pack(side="left")
        self.memory_search = ttk.Entry(controls)
        self.memory_search.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(controls, text="Search", command=self.search_memory).pack(side="left")
        ttk.Button(controls, text="Add memory", command=self.add_memory).pack(
            side="left", padx=6
        )
        self.memory_view = tk.Text(tab, wrap="word")
        self.memory_view.pack(fill="both", expand=True, padx=8, pady=8)
        self.refresh_memories()

    def refresh_memories(self):
        self._show_memories(self.context.memory.list_memories())

    def _show_memories(self, rows):
        self.memory_view.delete("1.0", tk.END)
        for row in rows:
            self.memory_view.insert(
                tk.END, f"[{row['category']}] {row['content']}\n\n"
            )

    def search_memory(self):
        query = self.memory_search.get().strip()
        rows = (
            self.context.memory.search(query)
            if query
            else self.context.memory.list_memories()
        )
        self._show_memories(rows)

    def add_memory(self):
        content = simpledialog.askstring("Add memory", "Memory content:")
        if content:
            category = simpledialog.askstring(
                "Memory category", "Category:", initialvalue="general"
            )
            self.context.memory.create_memory(content, category or "general")
            self.context.audit.record("memory", "creator", "create", "memory", "ok")
            self.refresh_memories()

    def _build_development(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Development")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="y", padx=8, pady=8)
        ttk.Button(left, text="Create job", command=self.create_job).pack(fill="x")
        ttk.Button(left, text="Refresh", command=self.refresh_jobs).pack(
            fill="x", pady=6
        )
        ttk.Button(left, text="Approve", command=self.approve_patch).pack(fill="x")
        ttk.Button(left, text="Reject", command=self.reject_patch).pack(
            fill="x", pady=6
        )
        ttk.Button(left, text="Run tests", command=self.run_job_tests).pack(fill="x")
        ttk.Button(left, text="Integrate", command=self.integrate_patch).pack(
            fill="x", pady=6
        )
        self.job_list = tk.Listbox(left, width=34)
        self.job_list.pack(fill="both", expand=True, pady=6)
        right = ttk.Frame(tab)
        right.pack(side="right", fill="both", expand=True)
        self.candidate_path = ttk.Entry(right)
        self.candidate_path.pack(fill="x", padx=8, pady=(8, 2))
        self.candidate_path.insert(0, "candidate.txt")
        self.candidate_content = tk.Text(right, height=8)
        self.candidate_content.pack(fill="x", padx=8, pady=4)
        ttk.Button(right, text="Prepare candidate", command=self.prepare_candidate).pack(
            anchor="e", padx=8
        )
        self.diff_view = tk.Text(right, wrap="none")
        self.diff_view.pack(fill="both", expand=True, padx=8, pady=8)
        self.selected_patch_id = None
        self.refresh_jobs()

    def refresh_jobs(self):
        self.job_list.delete(0, tk.END)
        for row in self.context.development.list_jobs():
            self.job_list.insert(
                tk.END, f"{row['id']}: {row['status']} | {row['request'][:50]}"
            )

    def _selected_job_id(self):
        selection = self.job_list.curselection()
        if not selection:
            messagebox.showerror("No job selected", "Select a development job")
            return None
        return int(self.job_list.get(selection[0]).split(":", 1)[0])

    def create_job(self):
        request = simpledialog.askstring("Development job", "What should be changed?")
        if not request:
            return
        self.context.development.create_job(request)
        self.refresh_jobs()

    def prepare_candidate(self):
        job_id = self._selected_job_id()
        if job_id is None:
            return
        try:
            patch = self.context.development.prepare_candidate(
                job_id,
                self.candidate_path.get().strip(),
                self.candidate_content.get("1.0", tk.END),
            )
        except Exception as exc:
            messagebox.showerror("Candidate preparation failed", str(exc))
            return
        self.selected_patch_id = patch["id"]
        self.diff_view.delete("1.0", tk.END)
        self.diff_view.insert(tk.END, patch["diff"] or "(No textual diff)")

    def approve_patch(self):
        if self.selected_patch_id is None:
            messagebox.showerror("No patch", "Prepare a candidate first")
            return
        self.context.development.approve_patch(self.selected_patch_id)
        messagebox.showinfo("Patch approved", "Explicit approval recorded")
        self.refresh_jobs()

    def reject_patch(self):
        if self.selected_patch_id is None:
            messagebox.showerror("No patch", "Prepare a candidate first")
            return
        self.context.development.reject_patch(self.selected_patch_id)
        messagebox.showinfo("Patch rejected", "Production files were unchanged")
        self.refresh_jobs()

    def run_job_tests(self):
        job_id = self._selected_job_id()
        if job_id is None:
            return
        command = simpledialog.askstring(
            "Test command",
            "Command arguments without shell operators:",
            initialvalue="python3 -m unittest discover -s tests",
        )
        if not command:
            return
        result = self.context.development.execute_in_workspace(job_id, command.split())
        self.diff_view.delete("1.0", tk.END)
        self.diff_view.insert(
            tk.END,
            f"Exit: {result['exit_code']} | {result['result']}\n\n"
            f"STDOUT:\n{result['stdout']}\n\nSTDERR:\n{result['stderr']}",
        )

    def integrate_patch(self):
        if self.selected_patch_id is None:
            messagebox.showerror("No patch", "Prepare a candidate first")
            return
        try:
            result = self.context.development.integrate(
                self.selected_patch_id,
                ["python3", "-m", "unittest", "discover", "-s", "tests"],
            )
        except Exception as exc:
            messagebox.showerror("Integration blocked", str(exc))
            return
        if result["ok"]:
            messagebox.showinfo("Integration complete", "Post-integration checks passed")
        else:
            messagebox.showwarning(
                "Integration rolled back",
                "Validation failed and the checkpoint was restored",
            )
        self.refresh_jobs()

    def _build_vault(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Creator Vault")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", padx=8, pady=8)
        for text, command in (
            ("Setup/Unlock", self.unlock_vault),
            ("Lock", self.lock_vault),
            ("New", self.create_vault_file),
            ("Import", self.import_vault_file),
            ("Save", self.save_vault_file),
            ("Rename", self.rename_vault_file),
            ("Delete", self.delete_vault_file),
            ("Toggle governing", self.toggle_governing),
        ):
            ttk.Button(controls, text=text, command=command).pack(
                side="left", padx=(0, 4)
            )
        pane = ttk.Panedwindow(tab, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=8, pady=8)
        self.vault_list = tk.Listbox(pane)
        pane.add(self.vault_list, weight=1)
        self.vault_list.bind("<<ListboxSelect>>", self.open_vault_file)
        self.vault_editor = tk.Text(pane, wrap="word")
        pane.add(self.vault_editor, weight=3)
        self.current_vault_name = None
        self.refresh_vault()

    def refresh_vault(self):
        self.vault_list.delete(0, tk.END)
        for name in self.context.vault.list_documents():
            suffix = " [GOVERNING]" if self.context.vault.is_governing(name) else ""
            self.vault_list.insert(tk.END, name + suffix)
        self.refresh_status()

    def unlock_vault(self):
        passphrase = simpledialog.askstring(
            "Creator Vault", "Passphrase:", show="*"
        )
        if passphrase is None:
            return
        if self.context.vault._auth_row() is None:
            try:
                self.context.vault.setup_passphrase(passphrase)
                messagebox.showinfo("Creator Vault", "Vault passphrase configured")
            except Exception as exc:
                messagebox.showerror("Creator Vault", str(exc))
        elif not self.context.vault.unlock(passphrase):
            messagebox.showerror("Creator Vault", "Incorrect passphrase")
        self.refresh_vault()

    def lock_vault(self):
        self.context.vault.lock()
        self.current_vault_name = None
        self.vault_editor.delete("1.0", tk.END)
        self.refresh_vault()

    def create_vault_file(self):
        name = simpledialog.askstring("New Vault file", "Document name:")
        if not name:
            return
        try:
            self.context.vault.create_document(name)
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
        self.refresh_vault()

    def import_vault_file(self):
        path = filedialog.askopenfilename(title="Import text document")
        if not path:
            return
        name = simpledialog.askstring(
            "Imported document name",
            "Vault name:",
            initialvalue=Path(path).name,
        )
        try:
            self.context.vault.import_document(Path(path), name)
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
        self.refresh_vault()

    def open_vault_file(self, event=None):
        selection = self.vault_list.curselection()
        if not selection:
            return
        name = self.vault_list.get(selection[0]).replace(" [GOVERNING]", "")
        try:
            content = self.context.vault.read_document(name)
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
            return
        self.current_vault_name = name
        self.vault_editor.delete("1.0", tk.END)
        self.vault_editor.insert(tk.END, content)

    def save_vault_file(self):
        if not self.current_vault_name:
            messagebox.showerror("Creator Vault", "Open a document first")
            return
        try:
            self.context.vault.save_document(
                self.current_vault_name,
                self.vault_editor.get("1.0", tk.END),
            )
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
        self.refresh_vault()

    def rename_vault_file(self):
        if not self.current_vault_name:
            messagebox.showerror("Creator Vault", "Open a document first")
            return
        new_name = simpledialog.askstring(
            "Rename Vault file",
            "New name:",
            initialvalue=self.current_vault_name,
        )
        if not new_name:
            return
        try:
            self.current_vault_name = self.context.vault.rename_document(
                self.current_vault_name, new_name
            )
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
        self.refresh_vault()

    def delete_vault_file(self):
        if not self.current_vault_name:
            messagebox.showerror("Creator Vault", "Open a document first")
            return
        if messagebox.askyesno(
            "Delete Vault file", f"Delete {self.current_vault_name}?"
        ):
            try:
                self.context.vault.delete_document(self.current_vault_name)
            except Exception as exc:
                messagebox.showerror("Creator Vault", str(exc))
            self.current_vault_name = None
            self.vault_editor.delete("1.0", tk.END)
            self.refresh_vault()

    def toggle_governing(self):
        if not self.current_vault_name:
            messagebox.showerror("Creator Vault", "Open a document first")
            return
        try:
            governing = not self.context.vault.is_governing(
                self.current_vault_name
            )
            self.context.vault.set_governing(
                self.current_vault_name, governing
            )
        except Exception as exc:
            messagebox.showerror("Creator Vault", str(exc))
        self.refresh_vault()

    def _build_status(self):
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Settings / Status")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", padx=8, pady=8)
        ttk.Button(controls, text="Refresh", command=self.refresh_status_view).pack(
            side="left"
        )
        ttk.Button(
            controls,
            text="Verify Vault integrity",
            command=self.verify_vault,
        ).pack(side="left", padx=6)
        ttk.Button(
            controls,
            text="Verify database",
            command=self.verify_database,
        ).pack(side="left")
        self.status_view = tk.Text(tab, wrap="word")
        self.status_view.pack(fill="both", expand=True, padx=8, pady=8)
        self.refresh_status_view()

    def refresh_status_view(self):
        status = self.context.status()
        lines = [json.dumps(status, indent=2), "", "Recent audit events:"]
        for event in self.context.audit.list(25):
            lines.append(
                f"{event['timestamp']} | {event['event_type']} | "
                f"{event['actor']} | {event['action']} | {event['result']} | "
                f"{event['target'] or ''}"
            )
        self.status_view.delete("1.0", tk.END)
        self.status_view.insert(tk.END, "\n".join(lines))
        self.refresh_status()

    def verify_vault(self):
        ok, failures = self.context.vault.verify_integrity()
        messagebox.showinfo(
            "Creator Vault integrity",
            "Integrity OK" if ok else "Integrity failure: " + ", ".join(failures),
        )
        self.refresh_status_view()

    def verify_database(self):
        integrity = self.context.connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        violations = self.context.connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()
        messagebox.showinfo(
            "Database check",
            f"integrity_check: {integrity}\n"
            f"foreign_key_violations: {len(violations)}",
        )
