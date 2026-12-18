"""
ITI Schedule desktop app.

Opens a window to log in, pick a schedule file, preview the rows, run the
automation, and read a summary of the work done.

Linux:
    sudo apt install python3-tk
    ./iti-env/bin/python iti_gui.py

Windows later: same file, then package with PyInstaller. Paths are resolved
from the folder that contains this script (or the .exe).
"""

import os
import queue
import subprocess
import sys
import threading
from collections import Counter
from datetime import date
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError as e:  # pragma: no cover
    sys.exit(
        "Tkinter is not installed.\n"
        "Linux:  sudo apt install python3-tk\n"
        "Windows: install Python from python.org (Tkinter is included).\n"
        f"({e})"
    )

import customtkinter as ctk

from iti_corrections import COPY_ONLY, save_corrections
from iti_dialogs import (DuplicateDialog, InstructorConflictDialog, InstructorReviewDialog,
                         SchedulePicker, VerificationDialog)
from iti_files import EXTENSIONS
from iti_schedule import (
    Cancelled, default_schedule_file, friendly_error, overlapping_rows, preview_rows, read_rows,
    resolve_file_rows, run_schedule,
)
from iti_track import OUT, app_dir
from iti_ui import (
    ACCENT, BG, GREEN, HEADER, HOVER, INK, LINE, MUTED, PAPER, RED, TINT,
    button, card, entry, face, family, frame, icon, label,
)

VERIFY = "Verify only"
WRITE = "Write sessions"
PAGE_SIZE = 12


def open_path(path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def amount(n, noun):
    return f"{n} {noun}" + ("" if n == 1 else "s")


def initial_schedule():
    default = default_schedule_file()
    if default.is_file():
        return default
    candidates = [p for p in app_dir().iterdir() if not p.name.startswith((".", "~$"))
                  and p.suffix.lower() in EXTENSIONS and p.is_file()]
    return candidates[0] if len(candidates) == 1 else default


class ScheduleApp(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("light")
        super().__init__(fg_color=BG)
        self.title("ITI Schedule")
        self.geometry(f"{min(1240, self.winfo_screenwidth()-60)}x{min(810, self.winfo_screenheight()-110)}")
        self.minsize(960, 630)

        self.events = queue.Queue()
        self.worker = None
        self.stop_flag = threading.Event()
        self.loaded_file = None
        self.running = False
        self.closing = False
        self.rows = []
        self.source_rows = []
        self.selected_rows = []
        self.name_issues = []
        self.filter_text = tk.StringVar()
        self.filter_timer = None

        self.username = tk.StringVar()
        self.password = tk.StringVar()
        self.file_path = tk.StringVar(value=str(initial_schedule()))
        self.mode = tk.StringVar(value=VERIFY)
        self.limit_enabled = tk.BooleanVar(value=False)
        self.limit_value = tk.StringVar(value="1")
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.bind("<Control-o>", lambda _: self.browse_file())
        self.bind("<Control-r>", lambda _: self.load_file())
        self.after(120, self._poll)
        self.load_file()

    # ---------------------------------------------------------------- layout
    def _build(self):
        bar = frame(self, HEADER)
        bar.pack(fill="x")
        label(bar, "", image=icon("calendar", PAPER, 25), fg_color=ACCENT, width=40,
              height=40, corner_radius=10).pack(side="left", padx=(24, 12), pady=15)
        label(bar, "ITI Schedule", 21, PAPER, True).pack(side="left", padx=(0, 54))
        self.nav = {}
        for name, symbol in (("Schedule", "calendar"), ("Activity", "activity"), ("Summary", "chart")):
            tab = button(bar, name, lambda n=name: self.show(n), image=icon(symbol, PAPER),
                         width=122, height=38, border_width=0, text_color=PAPER, hover_color=HOVER)
            tab.pack(side="left", padx=3)
            self.nav[name] = tab
        button(bar, "Output folder", self.open_output, image=icon("folder", PAPER), width=152,
               fg_color=HEADER, border_color="#BB6875", text_color=PAPER,
               hover_color=HOVER).pack(side="right", padx=24)
        self._sidebar()
        self.views = {name: frame(self, BG) for name in self.nav}
        self._schedule(self.views["Schedule"])
        self._activity(self.views["Activity"])
        self._summary(self.views["Summary"])
        self.show("Schedule")

    def show(self, name):
        for key, panel in self.views.items():
            self.nav[key].configure(fg_color=ACCENT if key == name else HEADER)
            panel.pack_forget()
        self.views[name].pack(fill="both", expand=True, padx=28, pady=24)

    def _sidebar(self):
        side = frame(self, PAPER, width=318)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Frame(self, bg=LINE, width=1).pack(side="left", fill="y")
        self.run_btn = button(side, "", self.start_run, height=48, font=face(15, True),
                              text_color=PAPER, border_width=0)
        self.run_btn.pack(side="bottom", fill="x", padx=24, pady=(10, 24))
        self.feedback = label(side, "", 13, RED, wraplength=268)
        self.feedback.pack(side="bottom", fill="x", padx=24)
        form = ctk.CTkScrollableFrame(side, fg_color=PAPER, corner_radius=0,
                                      scrollbar_button_color=LINE)
        form.pack(expand=True, fill="both")
        body = frame(form)
        body.pack(fill="x", padx=(24, 8), pady=25)
        label(body, "  ITI account", 17, bold=True, image=icon("person", size=20),
              compound="left").pack(anchor="w")
        label(body, "Username", 13, bold=True).pack(anchor="w", pady=(22, 7))
        self.user_input = entry(body, textvariable=self.username)
        self.user_input.pack(fill="x")
        label(body, "Password", 13, bold=True).pack(anchor="w", pady=(15, 7))
        self.secret = entry(body, textvariable=self.password, show="•")
        self.secret.pack(fill="x")
        label(body, "  Passwords are never saved", 12, MUTED, image=icon("lock", MUTED, 15),
              compound="left").pack(anchor="w", pady=(10, 0))
        tk.Frame(body, bg=LINE, height=1).pack(fill="x", pady=24)
        label(body, "  Run settings", 17, bold=True, image=icon("settings", size=20),
              compound="left").pack(anchor="w")
        self.modes = ctk.CTkSegmentedButton(
            body, values=[VERIFY, WRITE], variable=self.mode, command=self._sync_controls,
            height=40, font=face(13, True), fg_color=TINT, unselected_color=TINT,
            unselected_hover_color=LINE, selected_color=PAPER, selected_hover_color=PAPER,
            text_color=INK)
        self.modes.pack(fill="x", pady=(20, 10))
        self.hint = label(body, "", 13, MUTED, wraplength=258)
        self.hint.pack(fill="x", pady=(0, 12))
        row = frame(body)
        row.pack(fill="x", pady=6)
        self.limit_check = ctk.CTkCheckBox(
            row, text="Limit writes to", variable=self.limit_enabled, font=face(14),
            border_color="#BFAFB4", text_color=INK, text_color_disabled="#908186", hover_color=HOVER,
            checkbox_width=19, checkbox_height=19, corner_radius=5, command=self._sync_controls)
        self.limit_check.pack(side="left")
        self.limit_input = entry(row, textvariable=self.limit_value, width=58, justify="center")
        self.limit_input.pack(side="right")
        self._sync_controls()

    def _sync_controls(self, *_):
        verify = self.mode.get() == VERIFY
        writable = not verify and not self.running
        for control in (self.user_input, self.secret, self.modes):
            control.configure(state="disabled" if self.running else "normal")
        self.limit_check.configure(state="normal" if writable else "disabled",
                                   fg_color=ACCENT if writable else "#CDBFC3")
        self.limit_input.configure(state="normal" if writable and self.limit_enabled.get() else "disabled")
        if verify:
            hint = "Compare previewed sessions with ITI without changing the schedule."
        else:
            hint = ("New sessions and missing instructor links are saved automatically. "
                    "The run pauses for existing sessions or instructor conflicts.")
        self.hint.configure(text=hint)
        if self.running:
            self.run_btn.configure(text="Stop run", command=self.stop_run, image=icon("stop", PAPER),
                                   fg_color=RED, hover_color="#94273B")
        else:
            self.run_btn.configure(text="Verify schedule" if verify else "Write sessions",
                                   image=icon("check" if verify else "play", PAPER, 20),
                                   command=self.start_run, state="normal", fg_color=ACCENT, hover_color=HOVER)

    def _schedule(self, panel):
        title = frame(panel)
        title.pack(fill="x", pady=(0, 18))
        label(title, "Schedule preview", 26, bold=True).pack(side="left")
        self.badge = label(title, "", 13, GREEN, True, height=30, fg_color=BG, corner_radius=14)
        self.badge.pack(side="right")
        self.review_btn = button(title, "Review time overlap", self.review_overlaps, width=190,
                                 image=icon("clock"), fg_color=TINT, text_color=ACCENT)
        file = card(panel)
        file.pack(fill="x")
        label(file, "", image=icon("sheet", ACCENT, 25), width=46, height=46, fg_color=TINT,
              corner_radius=10).pack(side="left", padx=(20, 14), pady=19)
        self.browse = button(file, "Change file", self.browse_file, text_color=ACCENT)
        self.browse.pack(side="right", padx=(6, 20))
        self.reload = button(file, "Reload", self.load_file, width=78, border_width=0, text_color=MUTED)
        self.reload.pack(side="right")
        details = frame(file)
        details.pack(side="left", expand=True, fill="x")
        self.filename = label(details, "", 16, bold=True, width=1)
        self.filename.pack(fill="x")
        self.folder = label(details, "", 12, MUTED, width=1)
        self.folder.pack(fill="x", pady=(4, 0))

        self.errors = ctk.CTkTextbox(panel, height=76, fg_color="#FFF0F0", text_color=RED,
                                    font=face(13), wrap="word", state="disabled")
        self.stats = frame(panel)
        self.stats.pack(fill="x", pady=18)
        self.metrics = []
        for i, (name, symbol, color, tint) in enumerate((
            ("Sessions", "calendar", ACCENT, TINT),
            ("Tracks", "tracks", ACCENT, TINT),
            ("Instructors", "person", ACCENT, TINT),
        )):
            self.stats.columnconfigure(i, weight=1, uniform="stats")
            tile = card(self.stats)
            tile.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 7, 0 if i == 2 else 7))
            label(tile, "", image=icon(symbol, color, 23), width=44, height=44, fg_color=tint,
                  corner_radius=11).pack(side="left", padx=(18, 13), pady=18)
            group = frame(tile)
            group.pack(side="left")
            count = label(group, "0", 22, bold=True)
            count.pack(anchor="w")
            self.metrics.append(count)
            label(group, name, 13, MUTED).pack(anchor="w")
        tools = frame(panel)
        tools.pack(fill="x", pady=(2, 12))
        label(tools, "Sessions", 19, bold=True).pack(side="left")
        self.search = entry(tools, textvariable=self.filter_text, width=206)
        self.search.pack(side="right")
        label(tools, "Search preview", 13, MUTED).pack(side="right", padx=10)
        self.filter_text.trace_add("write", self._filter_changed)
        self.pager = frame(panel, height=1)
        self.pager.pack(side="bottom", fill="x")
        self.preview = ctk.CTkScrollableFrame(panel, fg_color=BG, corner_radius=0,
                                              scrollbar_button_color=LINE)
        self.preview.pack(fill="both", expand=True)

    def _filter_changed(self, *_):
        if self.filter_timer:
            self.after_cancel(self.filter_timer)
        self.filter_timer = self.after(200, self.render_sessions)

    def render_sessions(self, page=0):
        if self.filter_timer:
            self.after_cancel(self.filter_timer)
            self.filter_timer = None
        self.preview.master.yview_moveto(0)
        for parent in (self.preview, self.pager):
            for widget in parent.winfo_children():
                widget.destroy()
        self.pager.configure(height=1)
        query = self.search.get().strip().casefold()
        rows = [row for row in self.rows if query in " ".join(map(str, row.values())).casefold()]
        if query:
            label(self.preview, f"Showing {len(rows)} of {len(self.rows)}. Search only filters the preview.",
                  13, ACCENT).pack(anchor="w", pady=(0, 10))
        if not rows:
            text = "No matching sessions." if query else "Choose a schedule with at least one valid session."
            label(self.preview, text, color=MUTED).pack(pady=24)
            return
        start = page * PAGE_SIZE
        if len(rows) > PAGE_SIZE:
            label(self.pager, f"{start + 1}–{min(start + PAGE_SIZE, len(rows))} of {len(rows)}",
                  13, MUTED).pack(side="left")
            if start + PAGE_SIZE < len(rows):
                button(self.pager, "Next", lambda: self.render_sessions(page + 1)).pack(side="right")
            if page:
                button(self.pager, "Previous", lambda: self.render_sessions(page - 1)).pack(side="right", padx=8)
        for row in rows[start:start + PAGE_SIZE]:
            self._session(row)

    def _session(self, row):
        item = card(self.preview)
        item.pack(fill="x", pady=(0, 12))
        day = date.fromisoformat(row["date"])
        stamp = ctk.CTkFrame(item, corner_radius=10, fg_color=TINT)
        stamp.pack(side="left", anchor="n", padx=(20, 18), pady=19)
        label(stamp, day.strftime("%b").upper(), 12, ACCENT, True).pack(padx=14, pady=(9, 0))
        label(stamp, day.strftime("%d"), 24, ACCENT, True).pack()
        label(stamp, str(day.year), 12, ACCENT).pack(pady=(0, 9))
        content = frame(item)
        content.pack(fill="x", expand=True, padx=(0, 20), pady=18)
        meta = frame(content)
        meta.pack(fill="x")
        label(meta, f"  {day:%A}   ·   {row['time']}", 13, MUTED, True,
              image=icon("clock", MUTED, 16), compound="left").pack(side="left")
        label(meta, f"   {row['mode']}   ", 12, GREEN, True, height=24, fg_color="#E3F7EE",
              corner_radius=6).pack(side="right")
        label(meta, f"   {row['type']}   ", 12, ACCENT, True, height=24, fg_color=TINT,
              corner_radius=6).pack(side="right", padx=7)
        course = label(content, row["course"], 16, bold=True, wraplength=400)
        course.pack(fill="x", pady=(10, 6))
        teacher = label(content, "  " + row["instructors"], 14, MUTED, image=icon("person", MUTED, 15),
                        compound="left", wraplength=400)
        teacher.pack(fill="x")
        tk.Frame(content, bg=LINE, height=1).pack(fill="x", pady=12)
        info = [row[key] for key in ("track", "branch", "intake", "program") if row[key]]
        if row["room"]:
            info.append("Room: " + row["room"])
        info.append(f"Row {row['line']}")
        where = label(content, "   ·   ".join(info), 13, MUTED, wraplength=400)
        where.pack(fill="x")

        def wrap(event):
            for field in (course, teacher, where):
                field.configure(wraplength=max(160, event.width - 30))
        content.bind("<Configure>", wrap)

    def _activity(self, panel):
        label(panel, "Run activity", 26, bold=True).pack(anchor="w")
        self.status = label(panel, "Start a run to see live updates.", color=MUTED)
        self.status.pack(anchor="w", pady=(6, 16))
        self.progress = ctk.CTkProgressBar(panel, height=5, mode="indeterminate", progress_color=ACCENT)
        self.progress.pack(fill="x", pady=(0, 16))
        self.progress.set(0)
        self.log = ctk.CTkTextbox(panel, wrap="word", state="disabled", fg_color="#302229",
                                  text_color=PAPER, font=face(), spacing3=6, border_spacing=16)
        self.log.pack(fill="both", expand=True)

    def _summary(self, panel):
        heading = frame(panel)
        heading.pack(fill="x")
        label(heading, "Work summary", 26, bold=True).pack(side="left")
        self.csv_buttons = []
        for text, path in (("Verification CSV", "verify_report.csv"), ("Entry CSV", "entry_log.csv")):
            btn = button(heading, text, lambda p=path: self.open_csv(p), state="disabled",
                         width=140 if text.startswith("Verification") else 100)
            btn.pack(side="right", padx=(8, 0))
            self.csv_buttons.append(btn)
        overview = card(panel)
        overview.pack(fill="x", pady=18)
        self.summary_text = label(overview, "No runs yet. Verify a schedule to compare it with ITI.",
                                  color=MUTED, wraplength=520)
        self.summary_text.pack(fill="x", padx=18, pady=16)
        self.names_btn = button(overview, "Review instructor names", self.review_names, width=222,
                                image=icon("person"), fg_color=TINT, text_color=ACCENT)
        controls = frame(panel)
        controls.pack(fill="x", pady=(0, 10))
        self.result_view = ctk.CTkSegmentedButton(
            controls, values=["Verification", "Session entries"], command=self._select_results,
            font=face(14, True), height=38, fg_color=LINE, unselected_color=LINE,
            unselected_hover_color=TINT, selected_color=PAPER, selected_hover_color=PAPER,
            text_color=INK)
        self.result_view.pack(side="left")
        self.compare_btn = button(controls, "View comparison", self._compare_selected, width=154,
                                  text_color=ACCENT, state="disabled")
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background=PAPER, foreground=INK, fieldbackground=PAPER,
                        rowheight=36, font=(family(), -13), borderwidth=0)
        style.configure("Treeview.Heading", background=TINT, foreground=INK, padding=8,
                        font=(family(), -13, "bold"), relief="flat")
        style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", PAPER)])
        self.entry_tree = self._tree(panel, (
            ("Status", 100), ("Action", 160), ("Session", 420), ("Message", 230), ("ID", 90)))
        self.verify_tree = self._tree(panel, (
            ("Track", 160), ("Row", 60), ("Details", 125), ("Date", 110), ("Time", 115),
            ("Course", 300), ("Actual (ITI)", 320), ("Differences", 300), ("Expected (file)", 320),
            ("Type", 90), ("Session", 148), ("ITI ID", 90)))
        self.verify_tree.configure(displaycolumns=("Session", "ITI ID", "Row", "Type", "Details", "Course", "Differences",
                                                   "Expected (file)", "Actual (ITI)", "Date", "Time", "Track"),
                                   selectmode="browse")
        self.verify_tree.tag_configure("exists", foreground=INK, background="#F5F8FA")
        self.verify_tree.bind("<Double-1>", lambda e: self._compare_selected()
                              if self.verify_tree.identify_row(e.y) else None)
        self.verify_tree.bind("<Return>", lambda _: self._compare_selected())
        self._select_results("Verification")

    def _compare_selected(self):
        selected = self.verify_tree.selection()
        if selected:
            VerificationDialog(self, self.verify_tree.item(selected[0], "values")).ask()

    def _select_results(self, name):
        self.result_view.set(name)
        self.compare_btn.pack_forget()
        if name == "Verification":
            self.compare_btn.pack(side="right")
        self.entry_tree.master.pack_forget()
        self.verify_tree.master.pack_forget()
        tree = self.verify_tree if name == "Verification" else self.entry_tree
        tree.master.pack(fill="both", expand=True)

    def _tree(self, parent, columns):
        area = frame(parent, PAPER)
        tree = ttk.Treeview(area, columns=[c for c, _ in columns], show="headings", height=2)
        for name, width in columns:
            tree.heading(name, text=name, anchor="w")
            tree.column(name, width=width, minwidth=60)
        for axis in ("x", "y"):
            bar = ctk.CTkScrollbar(area, orientation="horizontal" if axis == "x" else "vertical",
                                   command=getattr(tree, axis + "view"))
            tree.configure(**{axis + "scrollcommand": bar.set})
            bar.pack(side="bottom" if axis == "x" else "right", fill=axis)
        tree.pack(fill="both", expand=True)
        tree.tag_configure("attention", foreground=RED, background="#FFF2F2")
        return tree

    # ---------------------------------------------------------------- file
    def browse_file(self):
        if self.running:
            return
        path = SchedulePicker(self, app_dir() / self.file_path.get()).ask()
        if path:
            self.file_path.set(str(path))
            self.load_file()

    def _choose_file_row(self, current, incoming):
        return DuplicateDialog(self, *preview_rows([current, incoming])).ask()

    def review_overlaps(self):
        if self.running:
            return
        excluded = set()
        for first, second in overlapping_rows(self.selected_rows):
            if first["line"] in excluded or second["line"] in excluded:
                continue
            choice = DuplicateDialog(self, *preview_rows([first, second]), overlap=True).ask()
            if choice is None:
                return
            if choice != "both":
                excluded.add(first["line"] if choice else second["line"])
        self.selected_rows = [row for row in self.selected_rows if row["line"] not in excluded]
        self._display_rows(self.selected_rows)
        self.needs_review = False
        self.review_btn.pack_forget()
        self.badge.configure(text="   Overlap reviewed   ", text_color=GREEN, fg_color="#DBF5EA")
        self.badge.pack(side="right")

    def _display_rows(self, rows):
        self.rows = preview_rows(rows)
        self.filter_text.set("")
        self.render_sessions()
        tracks = {r["where"] for r in rows}
        instructors = {name.casefold() for row in rows for name in row["instructors"]}
        for metric, count in zip(self.metrics, (len(rows), len(tracks), len(instructors))):
            metric.configure(text=str(count))

    def load_file(self, *, before_run=False):
        if self.running:
            return False
        self.show("Schedule")
        self.feedback.configure(text="")
        path = app_dir() / self.file_path.get().strip()
        self.filename.configure(text=path.name)
        self.folder.configure(text=str(path.parent))
        try:
            if not path.is_file():
                raise FileNotFoundError("Use Change file to select an OpenDocument, Excel or CSV schedule.")
            rows, errors = read_rows(path)
            errors.extend(f"Row {r['line']}: enter a course name." for r in rows if not r["course"])
            if not rows and not errors:
                errors.append("No sessions found. Check the schedule headers and data rows.")
        except Exception as e:
            rows, errors = [], [friendly_error(e)]
        if before_run and not errors and self.loaded_file == str(path) and rows == self.source_rows:
            return True
        if errors or self.loaded_file != str(path) or rows != self.source_rows:
            self.name_issues = []
            self.names_btn.pack_forget()
        self.source_rows = rows
        if not errors:
            try:
                rows = resolve_file_rows(rows, self._choose_file_row)
            except Cancelled as exc:
                errors.append(str(exc))
        self.selected_rows = [] if errors else rows
        self._display_rows(rows)
        self.loaded_file = None if errors else str(path)
        self.needs_review = any(overlapping_rows(self.selected_rows))
        self.duplicate_count = len(self.source_rows) - len(rows)
        self.review_btn.pack_forget()
        self.badge.pack(side="right")
        if errors:
            self.badge.configure(text="   Needs attention   ", text_color=RED, fg_color="#FFE5E9")
            self.errors.pack(fill="x", before=self.stats, pady=(10, 0))
            self._set_text(self.errors, "\n".join(errors))
        else:
            duplicates = self.duplicate_count
            status = f"{amount(duplicates, 'duplicate')} resolved" if duplicates else "File ready"
            self.badge.configure(text=f"   {status}   ", text_color=GREEN, fg_color="#DBF5EA")
            self.errors.pack_forget()
            if self.needs_review:
                self.badge.pack_forget()
                self.review_btn.pack(side="right")
            if before_run:
                self.feedback.configure(text="Preview updated. Check the sessions, then start again.")
                return False
        return not errors

    def review_names(self):
        if self.running or not self.name_issues or not self.loaded_file:
            return
        path = Path(self.loaded_file)
        choices = InstructorReviewDialog(self, path, self.name_issues,
                                         copy_only=path.suffix.lower() in COPY_ONLY).ask()
        if not choices:
            return
        try:
            if choices == "open":
                open_path(path)
                self.show("Schedule")
                self.feedback.configure(text="Save your edits, then click Reload to review the schedule.")
                return
            target, backup = save_corrections(path, self.source_rows, choices)
        except Exception as exc:
            detail = friendly_error(exc) if isinstance(exc, (ValueError, PermissionError)) else (
                "Close the file in other apps and check that you can write to its folder, or edit it manually.")
            messagebox.showerror("Couldn’t update schedule", f"{detail}\n\nYour original file was not updated.",
                                 parent=self)
            return
        self._append_log(f"Updated {target}." + (f" Original saved as {backup}." if backup else ""))
        self.file_path.set(str(target))
        if self.load_file():
            self.feedback.configure(text="Schedule updated. Review the preview, enter your password and "
                                         "click Write sessions to submit again.", text_color=GREEN)
            self.secret.focus_set()

    # ---------------------------------------------------------------- run
    def start_run(self):
        if self.running:
            return
        self.feedback.configure(text_color=RED)
        if self.mode.get() == WRITE and self.filter_text.get().strip():
            self.show("Schedule")
            self.filter_text.set("")
            self.feedback.configure(text="Search cleared. Review the full schedule before writing.")
            return
        if not self.load_file(before_run=True):
            return
        username = self.username.get().strip()
        password = self.password.get()
        if not username or not password:
            self.feedback.configure(text="Enter your ITI username and password.")
            (self.user_input if not username else self.secret).focus_set()
            return
        verify = self.mode.get() == VERIFY
        limit = None
        if not verify and self.limit_enabled.get():
            try:
                limit = int(self.limit_value.get())
                if limit < 1:
                    raise ValueError
            except ValueError:
                self.feedback.configure(text="Enter a whole number greater than zero.")
                self.limit_input.focus_set()
                return

        self.running = True
        self.name_issues = []
        self.names_btn.pack_forget()
        self.stop_flag.clear()
        self._sync_controls()
        for btn in [self.browse, self.reload, self.review_btn, *self.csv_buttons]:
            btn.configure(state="disabled")
        for tree in (self.entry_tree, self.verify_tree):
            tree.delete(*tree.get_children())
        self.compare_btn.configure(state="disabled")
        self.summary_text.configure(text="Run in progress. Follow updates in Activity.", text_color=MUTED)
        self.status.configure(text="Verifying sessions…" if verify else "Preparing the schedule…", text_color=ACCENT)
        self.progress.start()
        self._set_text(self.log, "")
        self.show("Activity")
        self._append_log("Opening ITI in Chromium…")

        args = dict(
            file=self.loaded_file,
            prepared_rows=self.selected_rows,
            existing_fn=None if verify else self._existing_from_worker,
            busy_fn=None if verify else self._busy_from_worker,
            username=username,
            password=password,
            limit=limit,
            verify_only=verify,
            add_instructors=not verify,
            ask_before_write=False,
            log_fn=lambda msg: self.events.put(("log", msg)),
            plan_fn=lambda track, rows: self.events.put(("plan", track, rows)),
            should_stop=self.stop_flag.is_set,
            interactive=False,
        )
        self.password.set("")
        self.worker = threading.Thread(target=self._run_worker, args=(args,), daemon=True)
        self.worker.start()

    def _run_worker(self, args):
        try:
            result = run_schedule(**args)
            self.events.put(("done", result))
        except Exception as e:
            self.events.put(("error", friendly_error(e).replace(args["password"], "••••")))

    def _ask_from_worker(self, kind, *details):
        reply = queue.Queue()
        self.events.put((kind, *details, reply))
        return reply.get()

    def _busy_from_worker(self, chosen, row, reason):
        session = preview_rows([row])[0]
        session.update(chosen)
        return self._ask_from_worker("busy", session, reason)

    def _existing_from_worker(self, chosen, row, event):
        incoming = preview_rows([row])[0]
        incoming.update(chosen)
        current = dict(incoming, course=event.get("title") or row["course_name"],
                       instructors=event.get("InstructorName") or "", room=event.get("Room") or "",
                       mode="Online" if event.get("isOnline") else "Offline")
        return self._ask_from_worker("duplicate", current, incoming)

    def _review_session(self, kind, first, second, reply):
        decision = None
        try:
            if not self.stop_flag.is_set():
                self.show("Activity")
                self.progress.stop()
                if kind == "busy":
                    self.status.configure(text="Waiting for your decision on an instructor conflict.")
                    decision = InstructorConflictDialog(self, first, second).ask()
                else:
                    self.status.configure(text="Review the existing ITI session.")
                    decision = DuplicateDialog(self, first, second, remote=True).ask()
        except Exception as exc:
            self._append_log(f"Could not review session: {exc}")
        finally:
            reply.put(decision)
        if decision is None or (kind == "busy" and not decision):
            self.stop_run()
        else:
            if kind == "duplicate":
                choice = "Replacement selected" if decision else "Kept existing ITI session"
                self._append_log(f"Row {second['line']}: {choice}")
            self.status.configure(text="Saving sessions…" if kind == "busy" else "Preparing the schedule…")
            self.progress.start()

    def stop_run(self):
        if self.running:
            self.stop_flag.set()
            self.status.configure(text="Stopping after the current step…")
            self.run_btn.configure(text="Stopping…", state="disabled")
            self._append_log("Stop requested. Waiting for the current step to finish.")

    def close_app(self):
        if not self.running:
            self.destroy()
        elif messagebox.askyesno("Stop and close?", "Wait for the current step to finish, then close ITI Schedule?"):
            self.closing = True
            self.stop_run()

    def _poll(self):
        try:
            for _ in range(75):
                item = self.events.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1])
                    if item[1].startswith("Verifying row ") and not self.stop_flag.is_set():
                        self.status.configure(text="Checking saved session details in ITI…")
                elif kind == "plan":
                    track, rows = item[1], item[2]
                    self._append_log(f"{track}  ·  {amount(len(rows), 'session')}")
                    if self.mode.get() == WRITE and not self.stop_flag.is_set():
                        self.status.configure(text="Saving sessions…")
                elif kind in ("duplicate", "busy"):
                    self._review_session(*item)
                elif kind == "done":
                    self._finish_run(item[1], error=None)
                elif kind == "error":
                    self._finish_run(None, error=item[1])
        except queue.Empty:
            pass
        if self.closing and not self.running:
            self.destroy()
            return
        self.after(120, self._poll)

    def _finish_run(self, result, error):
        self.running = False
        self.progress.stop()
        self.progress.set(0)
        self._sync_controls()
        self.browse.configure(state="normal")
        self.reload.configure(state="normal")
        self.review_btn.configure(state="normal")
        if error:
            self.status.configure(text="Run failed. See the details below.", text_color=RED)
            self._append_log("ERROR: " + error)
            self.summary_text.configure(text="Run failed. " + error.splitlines()[0], text_color=RED)
            self.show("Activity")
            return
        self._show_summary(result)
        self.status.configure(text="Run stopped." if result["cancelled"] else "Run complete.")
        self.show("Summary")
        if self.name_issues and not self.closing and not result["cancelled"]:
            self.review_names()

    def _show_summary(self, result):
        log_rows = result.get("log") or []
        report = result.get("report") or []
        actions = Counter(row["action"] for plan in result["plans"] for row in plan["rows"])
        writes = Counter(row[0] for row in log_rows)
        checks = Counter(row[2] for row in report)
        self.name_issues = result.get("name_issues") or []
        attention = (writes["FAILED"] or writes["BUSY"] or writes["CHECK"] or
                     checks["MISSING"] or checks["DIFFERENT"] or checks["CHECK"])
        state = "Stopped early" if result["cancelled"] else ("Needs attention" if attention else "Complete")
        lines = [f"{state}   ·   {Path(result['file']).name}   ·   {amount(result['rows'], 'session')} in "
                 f"{amount(result['tracks'], 'track')}"]
        duplicates = self.duplicate_count
        if duplicates:
            lines.append(f"{amount(duplicates, 'duplicate')} resolved in the file preview")
        if result["verify_only"]:
            lines.append("Verify only   ·   No changes made")
        else:
            lines.append(f"{writes['OK']} saved and verified   ·   {writes['CHECK']} to check   ·   {writes['FAILED']} failed")
            if writes["BUSY"]:
                lines.append(f"{amount(writes['BUSY'], 'instructor conflict')} — see Session entries.")
            if self.name_issues:
                lines.append(f"Check {amount(len(self.name_issues), 'instructor name')} before submitting again.")
                self.names_btn.pack(anchor="w", padx=18, pady=(0, 14))
            replaced = sum(row[0] == "OK" and row[1] == "REPLACE" for row in log_rows)
            lines.append(f"{replaced} replaced   ·   {actions['SKIP (exists)']} kept   ·   {actions['NOT IN LIST']} unavailable"
                         f"   ·   {actions['later']} deferred")
        if report:
            found = checks["MATCH"] + checks["DIFFERENT"] + checks["EXISTS"]
            location = "already in ITI" if result["verify_only"] else "in ITI"
            lines.append(f"{found} {location}   ·   {checks['MISSING']} missing   ·   {checks['CHECK']} to check")
            lines.append(f"Details: {checks['MATCH']} matched   ·   {checks['DIFFERENT']} different   ·   "
                         f"{checks['EXISTS']} not verified")
        else:
            lines.append("No sessions were verified in this run.")
        self.summary_text.configure(text="\n".join(lines), text_color=RED if attention else INK)
        self._select_results("Session entries" if writes["FAILED"] or writes["BUSY"] or (log_rows and not report)
                             else "Verification")
        for btn, tree, data, index in zip(self.csv_buttons, (self.verify_tree, self.entry_tree),
                                          (report, log_rows), (2, 0)):
            btn.configure(state="normal" if data else "disabled")
            for row in data:
                tags = () if row[index] in ("MATCH", "OK") else ("attention",)
                values = list(row)
                if tree is self.verify_tree and row[index] == "EXISTS":
                    values[index] = "Not verified"
                    tags = ("exists",)
                tree.insert("", "end", values=values, tags=tags)
        if report:
            items = self.verify_tree.get_children()
            first = next((item for item in items if self.verify_tree.tag_has("attention", item)), items[0])
            self.verify_tree.selection_set(first)
            self.verify_tree.focus(first)
            self.verify_tree.see(first)
            self.compare_btn.configure(state="normal")

    # ---------------------------------------------------------------- helpers
    def open_output(self):
        try:
            OUT.mkdir(exist_ok=True)
            open_path(OUT)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("ITI Schedule", str(e))

    def open_csv(self, name):
        path = OUT / name
        if not path.exists():
            messagebox.showinfo("ITI Schedule", f"{name} is not there yet. Run the schedule first.")
            return
        try:
            open_path(path)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("ITI Schedule", str(e))

    def _append_log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", str(msg).rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_text(self, widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")


def main():
    app = ScheduleApp()
    app.mainloop()


if __name__ == "__main__":
    main()
