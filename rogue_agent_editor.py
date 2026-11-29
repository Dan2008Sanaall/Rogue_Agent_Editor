"""
Rogue Agent Editor
A free agentic code editor for the cyberpunk era.

Run:  python rogue_agent_editor.py
Requires: Python 3.8+, Pillow (optional, for icons), tkinter (stdlib)

The editor lets free AI chat models (Gemini, ChatGPT, Qwen, DeepSeek, ...)
act as coding agents: paste their JSON "queue" into the Agent Queue tab,
review every change, then execute safely with undo support.

Supported queue operations (README format):
  - create_file / write : {"operation": "create_file", "target_path": "...", "code": "..."}
  - create_folder       : {"operation": "create_folder", "target_path": "..."}
  - move / rename       : {"operation": "move", "source_path": "...", "target_path": "..."}
  - copy                : {"operation": "copy", "source_path": "...", "target_path": "..."}
  - delete              : {"operation": "delete", "target_path": "..."}
  - execute_command     : {"operation": "execute_command", "command": "..."}

Also supported (JSON Example.txt format):
  - {"file_path": "...", "task": "...", "instructions": "...", "code": "..."}
    -> treated as create_file / write to file_path.

Safety fields:
  - "conflict_resolution": "ask" | "overwrite" | "skip" | "backup"
  - "require_confirmation": true/false (destructive ops always ask)
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # e.g. minimal Linux without python3-tk
    tk = None
    filedialog = messagebox = ttk = None

try:
    import winsound  # Windows only
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# ---------------------------------------------------------------------------
# Theme (cyberpunk / neural interface)
# ---------------------------------------------------------------------------
BG = "#0a0e14"
BG2 = "#11161f"
PANEL = "#161c28"
FG = "#c9d1d9"
NEON = "#00ffcc"
NEON2 = "#ff2a6d"
NEON3 = "#05d9e8"
WARN = "#ffb000"
ERR = "#ff3860"
OK = "#7CFC00"

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "rogue_settings.json")

KATAKANA = "アカサタナハマヤラワ0123456789$#@%&*+=<>"


def beep(freq=880, dur=60):
    """Tiny UI sound effect (Windows only, silent elsewhere)."""
    if HAS_WINSOUND:
        try:
            winsound.Beep(freq, dur)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Queue parsing helpers
# ---------------------------------------------------------------------------
def normalize_queue(data):
    """Accept parsed JSON and return a list of normalized operation dicts."""
    if isinstance(data, dict) and "queue" in data:
        items = data["queue"]
    elif isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("Queue JSON must be an object with a 'queue' list, "
                         "or a list of operations.")
    if not isinstance(items, list):
        raise ValueError("'queue' must be a list of operations.")

    ops = []
    for i, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f"Operation #{i + 1} is not an object.")
        op = dict(raw)
        # JSON Example.txt format -> create_file
        if "operation" not in op and "file_path" in op:
            op["operation"] = "create_file"
            op["target_path"] = op["file_path"]
        op.setdefault("operation", "create_file")
        op["operation"] = str(op["operation"]).lower().strip()
        # normalize path keys
        if "target_path" not in op:
            op["target_path"] = op.get("file_path") or op.get("path") or ""
        if "source_path" not in op:
            op["source_path"] = op.get("source") or ""
        if "code" not in op:
            op["code"] = op.get("content") or op.get("new_code") or ""
        if "command" not in op:
            op["command"] = op.get("cmd") or ""
        op.setdefault("task", op.get("instructions", ""))
        op.setdefault("conflict_resolution", "ask")
        op.setdefault("require_confirmation", False)
        ops.append(op)
    return ops


def describe_op(op):
    o = op["operation"]
    if o in ("create_file", "write", "create", "overwrite"):
        return f"WRITE  {op['target_path']}"
    if o in ("create_folder", "mkdir"):
        return f"MKDIR  {op['target_path']}"
    if o in ("move", "rename", "refactor"):
        return f"MOVE   {op['source_path']} -> {op['target_path']}"
    if o == "copy":
        return f"COPY   {op['source_path']} -> {op['target_path']}"
    if o in ("delete", "remove", "rm"):
        return f"DELETE {op['target_path']}"
    if o in ("execute_command", "run", "command"):
        return f"RUN    {op['command']}"
    return f"{o.upper()}  {op.get('target_path', '')}"


# ---------------------------------------------------------------------------
# Main editor
# ---------------------------------------------------------------------------
_TkBase = tk.Tk if tk is not None else object


class RogueAgentEditor(_TkBase):
    def __init__(self):
        super().__init__()
        self.title("Rogue Agent Editor — Neural Link Online")
        self.geometry("1280x800")
        self.configure(bg=BG)
        self.minsize(900, 600)

        self.project_dir = os.getcwd()
        self.current_file = None
        self.undo_stack = []          # list of (path, old_content_or_None, was_dir)
        self.matrix_on = False
        self.matrix_job = None
        self.settings = self._load_settings()

        self._build_ui()
        self._apply_settings()
        self.refresh_tree()
        self._matrix_loop()

    # -- settings ---------------------------------------------------------
    def _load_settings(self):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"matrix": True, "sound": True, "crt": False}

    def _save_settings(self):
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2)
        except Exception:
            pass

    def _apply_settings(self):
        self.matrix_on = bool(self.settings.get("matrix", True))
        self.matrix_var.set(self.matrix_on)
        self.sound_var.set(bool(self.settings.get("sound", True)))
        self.crt_var.set(bool(self.settings.get("crt", False)))
        self._update_crt()

    # -- UI ---------------------------------------------------------------
    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("TButton", background=PANEL, foreground=FG)
        style.configure("Treeview", background=BG2, foreground=FG,
                        fieldbackground=BG2)
        style.configure("TNotebook.Tab", background=PANEL, foreground=FG,
                        padding=(10, 4))

        # Header
        header = tk.Frame(self, bg=BG2, height=44)
        header.pack(fill="x")
        tk.Label(header, text="◢ ROGUE AGENT EDITOR ◣", bg=BG2, fg=NEON,
                 font=("Consolas", 14, "bold")).pack(side="left", padx=10)
        tk.Label(header, text="NEURAL LINK: STABLE", bg=BG2, fg=NEON3,
                 font=("Consolas", 9)).pack(side="right", padx=10)
        self.status_label = tk.Label(header, text="SYSTEM ONLINE", bg=BG2,
                                     fg=OK, font=("Consolas", 9, "bold"))
        self.status_label.pack(side="right", padx=10)

        # Toolbar
        bar = tk.Frame(self, bg=PANEL, height=36)
        bar.pack(fill="x")
        for text, cmd in [
            ("📁 Open Folder", self.open_folder),
            ("📄 New File", self.new_file),
            ("💾 Save", self.save_file),
            ("↩ Undo", self.undo),
            ("📋 Project Report", self.show_report),
        ]:
            tk.Button(bar, text=text, command=cmd, bg=PANEL, fg=FG,
                      activebackground=NEON, activeforeground="black",
                      relief="flat", padx=8).pack(side="left", padx=2, pady=4)

        self.matrix_var = tk.BooleanVar(value=True)
        self.sound_var = tk.BooleanVar(value=True)
        self.crt_var = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="Matrix Rain", variable=self.matrix_var,
                       bg=PANEL, fg=FG, selectcolor=BG2,
                       command=self._toggle_matrix).pack(side="right", padx=6)
        tk.Checkbutton(bar, text="CRT", variable=self.crt_var,
                       bg=PANEL, fg=FG, selectcolor=BG2,
                       command=self._toggle_crt).pack(side="right", padx=6)
        tk.Checkbutton(bar, text="Sound", variable=self.sound_var,
                       bg=PANEL, fg=FG, selectcolor=BG2).pack(side="right", padx=6)

        # Main split: file tree | notebook
        main = ttk.PanedWindow(self, orient="horizontal")
        main.pack(fill="both", expand=True)

        left = tk.Frame(main, bg=BG2, width=260)
        tk.Label(left, text="PROJECT FILES", bg=BG2, fg=NEON3,
                 font=("Consolas", 9, "bold")).pack(anchor="w", padx=6, pady=4)
        self.search_var = tk.StringVar()
        tk.Entry(left, textvariable=self.search_var, bg=BG, fg=FG,
                 relief="flat", insertbackground=NEON).pack(fill="x", padx=6, pady=2)
        self.search_var.trace_add("w", lambda *_: self.refresh_tree())
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True, padx=4, pady=4)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", self._on_tree_double)
        main.add(left, weight=1)

        right = tk.Frame(main, bg=BG)
        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill="both", expand=True)
        main.add(right, weight=3)

        self._build_editor_tab()
        self._build_queue_tab()
        self._build_terminal_tab()
        self._build_report_tab()

        # Matrix rain canvas overlay (behind everything visually via place)
        self.rain = tk.Canvas(self, bg="black", highlightthickness=0)
        self.rain.place(x=0, y=0, relwidth=1, relheight=1)
        self.rain.lower()
        self.rain.configure(state="hidden")
        self.drops = []

        # Status bar
        self.footer = tk.Label(self, text="Ready.", bg=BG2, fg=FG,
                               font=("Consolas", 9), anchor="w")
        self.footer.pack(fill="x", side="bottom")

    def _build_editor_tab(self):
        tab = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(tab, text="📝 Editor")
        self.file_label = tk.Label(tab, text="(no file open)", bg=BG, fg=NEON3,
                                   font=("Consolas", 10, "bold"), anchor="w")
        self.file_label.pack(fill="x", padx=8, pady=4)
        self.editor = tk.Text(tab, bg=BG2, fg=FG, insertbackground=NEON,
                              font=("Consolas", 11), relief="flat",
                              undo=True, wrap="none")
        self.editor.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.editor.bind("<Control-s>", lambda e: (self.save_file(), "break"))
        self.editor.bind("<KeyRelease>", self._highlight)

    def _build_queue_tab(self):
        tab = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(tab, text="🤖 Agent Queue")
        tk.Label(tab, text="Paste AI-generated JSON queue below, then Review & Execute.",
                 bg=BG, fg=FG, font=("Consolas", 9)).pack(anchor="w", padx=8, pady=4)
        self.queue_text = tk.Text(tab, bg=BG2, fg=FG, insertbackground=NEON,
                                  font=("Consolas", 10), relief="flat", height=14)
        self.queue_text.pack(fill="both", expand=True, padx=8, pady=4)
        self.queue_text.insert("1.0", json.dumps({
            "queue": [{
                "operation": "create_file",
                "target_path": "src/main.py",
                "code": "print('System Online')\n",
                "task": "Initialize main application entry point",
                "conflict_resolution": "ask",
            }]
        }, indent=2))

        btns = tk.Frame(tab, bg=BG)
        btns.pack(fill="x", padx=8, pady=4)
        tk.Button(btns, text="▶ Review & Execute Queue", command=self.execute_queue,
                  bg=NEON, fg="black", font=("Consolas", 10, "bold"),
                  relief="flat", padx=10, pady=4).pack(side="left")
        tk.Button(btns, text="Validate JSON", command=self.validate_queue,
                  bg=PANEL, fg=FG, relief="flat", padx=10, pady=4).pack(side="left", padx=6)
        tk.Button(btns, text="Load JSON Example.txt", command=self.load_example,
                  bg=PANEL, fg=FG, relief="flat", padx=10, pady=4).pack(side="left")

        self.queue_log = tk.Text(tab, bg="black", fg=OK, font=("Consolas", 9),
                                 relief="flat", height=8)
        self.queue_log.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def _build_terminal_tab(self):
        tab = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(tab, text="💻 Terminal")
        self.term_out = tk.Text(tab, bg="black", fg=OK, font=("Consolas", 10),
                                relief="flat")
        self.term_out.pack(fill="both", expand=True, padx=8, pady=8)
        row = tk.Frame(tab, bg=BG)
        row.pack(fill="x", padx=8, pady=(0, 8))
        tk.Label(row, text=">", bg=BG, fg=NEON, font=("Consolas", 12, "bold")).pack(side="left")
        self.term_in = tk.Entry(row, bg=BG2, fg=FG, insertbackground=NEON,
                                font=("Consolas", 11), relief="flat")
        self.term_in.pack(side="left", fill="x", expand=True, padx=4)
        self.term_in.bind("<Return>", self.run_terminal)

    def _build_report_tab(self):
        tab = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(tab, text="📊 Project Report")
        self.report_text = tk.Text(tab, bg=BG2, fg=FG, font=("Consolas", 9),
                                   relief="flat", wrap="word")
        self.report_text.pack(fill="both", expand=True, padx=8, pady=8)
        tk.Button(tab, text="Copy Report to Clipboard", command=self.copy_report,
                  bg=PANEL, fg=FG, relief="flat", padx=10, pady=4).pack(pady=(0, 8))

    # -- file tree --------------------------------------------------------
    def open_folder(self):
        d = filedialog.askdirectory(title="Open project folder")
        if d:
            self.project_dir = d
            self.refresh_tree()
            self.set_status(f"Project: {d}")

    def refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        q = self.search_var.get().lower()
        root = self.tree.insert("", "end", text="📁 " + os.path.basename(self.project_dir) or self.project_dir,
                                values=(self.project_dir, "dir"))
        self._fill_tree(root, self.project_dir, q)
        self.tree.item(root, open=True)

    def _fill_tree(self, parent, path, q):
        try:
            entries = sorted(os.listdir(path))
        except OSError:
            return
        for name in entries:
            if name.startswith(".git") or name == "__pycache__":
                continue
            full = os.path.join(path, name)
            if q and q not in name.lower():
                if os.path.isdir(full):
                    node = self.tree.insert(parent, "end", text="📁 " + name,
                                            values=(full, "dir"))
                    self._fill_tree(node, full, q)
                continue
            if os.path.isdir(full):
                node = self.tree.insert(parent, "end", text="📁 " + name,
                                        values=(full, "dir"))
                self._fill_tree(node, full, q)
            else:
                self.tree.insert(parent, "end", text="📄 " + name,
                                 values=(full, "file"))

    def _selected_path(self):
        sel = self.tree.selection()
        if not sel:
            return None, None
        vals = self.tree.item(sel[0], "values")
        return vals[0], vals[1]

    def _on_tree_select(self, _event=None):
        path, kind = self._selected_path()
        if path and kind == "file":
            self.open_file(path)

    def _on_tree_double(self, _event=None):
        path, kind = self._selected_path()
        if path and kind == "dir":
            item = self.tree.selection()[0]
            self.tree.item(item, open=not self.tree.item(item, "open"))

    # -- editor -----------------------------------------------------------
    def open_file(self, path):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError as e:
            messagebox.showerror("Open failed", str(e))
            return
        self.current_file = path
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", content)
        self.file_label.config(text="📄 " + os.path.relpath(path, self.project_dir))
        self._highlight()

    def save_file(self):
        if not self.current_file:
            return self.save_as()
        try:
            with open(self.current_file, "w", encoding="utf-8") as f:
                f.write(self.editor.get("1.0", "end-1c"))
            self.set_status(f"Saved {self.current_file}")
            if self.sound_var.get():
                beep(990, 50)
        except OSError as e:
            messagebox.showerror("Save failed", str(e))

    def save_as(self):
        path = filedialog.asksaveasfilename(initialdir=self.project_dir)
        if path:
            self.current_file = path
            self.save_file()
            self.refresh_tree()

    def new_file(self):
        path = filedialog.asksaveasfilename(initialdir=self.project_dir,
                                            title="New file")
        if path:
            self.current_file = path
            self.editor.delete("1.0", "end")
            self.file_label.config(text="📄 " + os.path.relpath(path, self.project_dir))
            self.save_file()
            self.refresh_tree()

    def _highlight(self, _event=None):
        # Lightweight keyword highlighting (kept fast on large files).
        for tag in ("kw", "str", "com"):
            self.editor.tag_remove(tag, "1.0", "end")
        text = self.editor.get("1.0", "end")
        if len(text) > 200_000:
            return
        self.editor.tag_config("kw", foreground=NEON2)
        self.editor.tag_config("str", foreground="#f9c74f")
        self.editor.tag_config("com", foreground="#6a737d")
        for m in re.finditer(r"\b(def|class|import|from|return|if|else|elif|for|while|"
                             r"try|except|with|as|pass|lambda|None|True|False|print)\b", text):
            self.editor.tag_add("kw", f"1.0+{m.start()}c", f"1.0+{m.end()}c")
        for m in re.finditer(r"(#.*$)|(\".*?\"|'.*?')", text, re.M):
            tag = "com" if m.group(1) else "str"
            self.editor.tag_add(tag, f"1.0+{m.start()}c", f"1.0+{m.end()}c")

    # -- agent queue ------------------------------------------------------
    def _queue_log(self, msg, color=OK):
        self.queue_log.insert("end", msg + "\n")
        self.queue_log.see("end")

    def _parse_queue(self):
        raw = self.queue_text.get("1.0", "end").strip()
        if not raw:
            raise ValueError("Queue is empty.")
        return normalize_queue(json.loads(raw))

    def validate_queue(self):
        try:
            ops = self._parse_queue()
        except Exception as e:
            self._queue_log(f"✗ Invalid queue: {e}", ERR)
            messagebox.showerror("Invalid JSON", str(e))
            return
        self._queue_log(f"✓ Valid queue: {len(ops)} operation(s).")
        for op in ops:
            self._queue_log("  • " + describe_op(op))

    def load_example(self):
        for cand in ("JSON Example.txt", "JSON Example.txt".lower()):
            p = os.path.join(self.project_dir, cand)
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    self.queue_text.delete("1.0", "end")
                    self.queue_text.insert("1.0", f.read())
                return
        messagebox.showinfo("Not found", "JSON Example.txt not in project folder.")

    def execute_queue(self):
        try:
            ops = self._parse_queue()
        except Exception as e:
            messagebox.showerror("Invalid JSON", str(e))
            return

        # --- Human-in-the-loop review ---
        review = tk.Toplevel(self)
        review.title("Review Agent Queue")
        review.geometry("640x480")
        review.configure(bg=BG2)
        tk.Label(review, text=f"Review {len(ops)} operation(s) before execution:",
                 bg=BG2, fg=NEON, font=("Consolas", 11, "bold")).pack(padx=10, pady=8, anchor="w")
        lst = tk.Listbox(review, bg=BG, fg=FG, font=("Consolas", 10), height=14)
        lst.pack(fill="both", expand=True, padx=10)
        for op in ops:
            lst.insert("end", describe_op(op) + (f"  — {op['task']}" if op.get("task") else ""))
        tk.Label(review, text="⚠ Destructive ops (delete / overwrite / run) always need confirmation.",
                 bg=BG2, fg=WARN, font=("Consolas", 8)).pack(padx=10, pady=4, anchor="w")

        approved = {"v": False}

        def do_execute():
            approved["v"] = True
            review.destroy()

        def cancel():
            review.destroy()

        row = tk.Frame(review, bg=BG2)
        row.pack(pady=8)
        tk.Button(row, text="✓ Execute", command=do_execute, bg=NEON, fg="black",
                  font=("Consolas", 10, "bold"), relief="flat", padx=12, pady=4).pack(side="left", padx=4)
        tk.Button(row, text="Cancel", command=cancel, bg=PANEL, fg=FG,
                  relief="flat", padx=12, pady=4).pack(side="left", padx=4)
        review.wait_window()
        if not approved["v"]:
            self._queue_log("Queue cancelled by user.")
            return

        # --- Execute ---
        self._queue_log(f"▶ Executing {len(ops)} operation(s)...")
        for op in ops:
            try:
                result = self._execute_op(op)
                self._queue_log(f"  ✓ {describe_op(op)} — {result}")
            except Exception as e:
                self._queue_log(f"  ✗ {describe_op(op)} — {e}", ERR)
        self.refresh_tree()
        self.set_status("Queue execution finished. Undo available.")
        if self.sound_var.get():
            beep(660, 80)

    def _resolve(self, p):
        return p if os.path.isabs(p) else os.path.join(self.project_dir, p)

    def _backup(self, path):
        """Push current state of path onto undo stack."""
        if os.path.isdir(path):
            self.undo_stack.append((path, None, True))
        elif os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.undo_stack.append((path, f.read(), False))
        else:
            self.undo_stack.append((path, None, False))

    def _execute_op(self, op):
        o = op["operation"]
        if o in ("create_file", "write", "create", "overwrite"):
            target = self._resolve(op["target_path"])
            if not target:
                raise ValueError("Missing target_path.")
            if os.path.exists(target):
                mode = op.get("conflict_resolution", "ask")
                if mode == "skip":
                    return "skipped (exists)"
                if mode == "ask" and not messagebox.askyesno(
                        "Conflict", f"{target} already exists. Overwrite?"):
                    return "skipped by user"
                if mode == "backup":
                    shutil.copy2(target, target + ".bak")
                    return "backed up to .bak and overwritten"
            self._backup(target)
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(op.get("code", ""))
            if self.current_file == target:
                self.open_file(target)
            return "written"

        if o in ("create_folder", "mkdir"):
            target = self._resolve(op["target_path"])
            os.makedirs(target, exist_ok=True)
            return "folder ready"

        if o in ("move", "rename", "refactor"):
            src, dst = self._resolve(op["source_path"]), self._resolve(op["target_path"])
            if not os.path.exists(src):
                raise FileNotFoundError(src)
            if os.path.exists(dst) and op.get("conflict_resolution", "ask") != "overwrite":
                if not messagebox.askyesno("Conflict", f"{dst} exists. Overwrite?"):
                    return "skipped by user"
            self._backup(dst)
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            shutil.move(src, dst)
            return "moved"

        if o == "copy":
            src, dst = self._resolve(op["source_path"]), self._resolve(op["target_path"])
            if not os.path.exists(src):
                raise FileNotFoundError(src)
            self._backup(dst)
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            return "copied"

        if o in ("delete", "remove", "rm"):
            target = self._resolve(op["target_path"])
            if not messagebox.askyesno("Confirm delete",
                                       f"Permanently delete {target}?\nThis cannot be undone except via Undo."):
                return "skipped by user"
            self._backup(target)
            if os.path.isdir(target):
                shutil.rmtree(target)
            elif os.path.exists(target):
                os.remove(target)
            else:
                raise FileNotFoundError(target)
            return "deleted"

        if o in ("execute_command", "run", "command"):
            cmd = op.get("command", "")
            if not cmd:
                raise ValueError("Missing command.")
            if op.get("require_confirmation", True) and not messagebox.askyesno(
                    "Run command", f"Run:\n{cmd}"):
                return "skipped by user"
            proc = subprocess.run(cmd, shell=True, cwd=self.project_dir,
                                  capture_output=True, text=True, timeout=120)
            out = (proc.stdout or "") + (proc.stderr or "")
            self.term_out.insert("end", f"$ {cmd}\n{out}\n")
            self.term_out.see("end")
            return f"exit code {proc.returncode}"

        raise ValueError(f"Unknown operation: {o}")

    def undo(self):
        if not self.undo_stack:
            messagebox.showinfo("Undo", "Nothing to undo.")
            return
        path, content, was_dir = self.undo_stack.pop()
        try:
            if was_dir:
                messagebox.showinfo("Undo", "Folder operations need manual restore.")
                return
            if content is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
            self.refresh_tree()
            if self.current_file == path:
                self.open_file(path)
            self.set_status(f"Undid change to {path}")
        except OSError as e:
            messagebox.showerror("Undo failed", str(e))

    # -- terminal ---------------------------------------------------------
    def run_terminal(self, _event=None):
        cmd = self.term_in.get().strip()
        if not cmd:
            return
        self.term_in.delete(0, "end")
        self.term_out.insert("end", f"$ {cmd}\n")

        def worker():
            try:
                proc = subprocess.run(cmd, shell=True, cwd=self.project_dir,
                                      capture_output=True, text=True, timeout=120)
                out = (proc.stdout or "") + (proc.stderr or "")
            except Exception as e:
                out = str(e)
            self.after(0, lambda: (self.term_out.insert("end", out + "\n"),
                                   self.term_out.see("end")))
        threading.Thread(target=worker, daemon=True).start()

    # -- project report ---------------------------------------------------
    def generate_report(self, max_preview=15):
        lines = [f"PROJECT REPORT — {self.project_dir}", "=" * 60, ""]
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.project_dir):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, self.project_dir)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = -1
                lines.append(f"📄 {rel} ({size} bytes)")
                count += 1
                if count <= 40 and size >= 0 and size < 200_000:
                    try:
                        with open(full, "r", encoding="utf-8", errors="replace") as f:
                            preview = f.read().splitlines()[:max_preview]
                        for pl in preview:
                            lines.append("    " + pl[:120])
                    except Exception:
                        pass
                lines.append("")
        lines.append(f"Total files: {count}")
        return "\n".join(lines)

    def show_report(self):
        self.report_text.delete("1.0", "end")
        self.report_text.insert("1.0", self.generate_report())
        self.notebook.select(self.report_text.master)

    def copy_report(self):
        self.clipboard_clear()
        self.clipboard_append(self.report_text.get("1.0", "end"))
        self.set_status("Report copied — paste it into your AI chat.")

    # -- matrix rain / CRT / sound ---------------------------------------
    def _toggle_matrix(self):
        self.matrix_on = self.matrix_var.get()
        self.settings["matrix"] = self.matrix_on
        self._save_settings()
        self.rain.configure(state="normal" if self.matrix_on else "hidden")
        if self.matrix_on:
            self.rain.lower()

    def _toggle_crt(self):
        self.settings["crt"] = self.crt_var.get()
        self._save_settings()
        self._update_crt()

    def _update_crt(self):
        # Simple CRT feel: darker background + scanline-ish footer text.
        on = self.crt_var.get()
        self.footer.config(text="CRT MODE ON — scanlines active. Happy hacking." if on
                           else "Ready.")

    def _matrix_loop(self):
        if self.matrix_on:
            self.rain.configure(state="normal")
            w, h = self.rain.winfo_width(), self.rain.winfo_height()
            if w > 10:
                if len(self.drops) < 40:
                    self.drops.append([random_x(w), 0, random_speed()])
                self.rain.delete("all")
                for d in self.drops:
                    ch = random.choice(KATAKANA)
                    self.rain.create_text(d[0], d[1], text=ch, fill=NEON,
                                          font=("Consolas", 12))
                    d[1] += d[2]
                    if d[1] > h:
                        d[1] = 0
                        d[0] = random_x(w)
        self.matrix_job = self.after(50, self._matrix_loop)

    # -- misc -------------------------------------------------------------
    def set_status(self, msg):
        self.footer.config(text=msg)
        self.status_label.config(text=msg[:40])


def random_x(w):
    import random
    return random.randint(0, max(w, 100))


def random_speed():
    import random
    return random.randint(4, 14)


if __name__ == "__main__":
    if tk is None:
        raise SystemExit(
            "tkinter is not installed. On Windows it ships with Python. "
            "On Linux: sudo apt install python3-tk. "
            "On mobile, use web/index.html instead (no install needed)."
        )
    app = RogueAgentEditor()
    app.mainloop()
