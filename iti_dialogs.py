"""Themed schedule dialogs, used only on the Tk thread."""

import tkinter as tk
from pathlib import Path
from tkinter import ttk

import customtkinter as ctk

from iti_files import EXTENSIONS, FORMAT_HINT
from iti_track import app_dir
from iti_ui import ACCENT, BG, HEADER, HOVER, INK, LINE, MUTED, PAPER, RED, TINT, button, card, entry, face, frame, icon, label


class Dialog(ctk.CTkToplevel):
    def __init__(self, parent, title, symbol):
        super().__init__(parent, fg_color=BG)
        self.withdraw()
        self.title(title)
        self.transient(parent)
        self.result = None
        self.bind("<Escape>", lambda _: self.destroy())
        header = frame(self, HEADER)
        header.pack(fill="x")
        label(header, "   " + title, 19, PAPER, True, image=icon(symbol, PAPER, 22),
              compound="left").pack(anchor="w", padx=22, pady=17)
        self.footer = frame(self, PAPER)
        self.footer.pack(side="bottom", fill="x")
        self.body = frame(self)
        self.body.pack(fill="both", expand=True, padx=20, pady=16)

    def finish(self, result):
        self.result = result
        self.destroy()

    def ask(self):
        self.master.update_idletasks()
        x = max(0, self.master.winfo_rootx() + (self.master.winfo_width() - 760) // 2)
        y = max(0, self.master.winfo_rooty() + (self.master.winfo_height() - 510) // 2)
        self.geometry(f"760x510+{x}+{y}")
        self.minsize(700, 440)
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.result


class SchedulePicker(Dialog):
    extensions = EXTENSIONS

    def __init__(self, parent, current):
        super().__init__(parent, "Open schedule", "folder")
        self.directory = app_dir()
        self.location = tk.StringVar(self)
        self.paths = {}
        bar = frame(self.body)
        bar.pack(fill="x", pady=(0, 14))
        button(bar, "Up", lambda: self.navigate(self.directory.parent), width=60).pack(side="left")
        address = entry(bar, textvariable=self.location)
        address.pack(side="left", fill="x", expand=True, padx=10)
        address.bind("<Return>", lambda _: self.go())
        button(bar, "Go", self.go, width=60).pack(side="right")

        shortcuts = frame(self.body)
        shortcuts.pack(side="left", fill="y", padx=(0, 12))
        home = Path.home()
        for name, folder in (("App folder", app_dir()), ("Home", home), ("Desktop", home / "Desktop"),
                             ("Documents", home / "Documents"), ("Downloads", home / "Downloads")):
            if folder.is_dir():
                button(shortcuts, name, lambda p=folder: self.navigate(p), width=138, anchor="w",
                       image=icon("folder"), border_width=0, fg_color=BG).pack(pady=2)

        self.listing = ttk.Treeview(self.body, columns=("name", "kind"), show="headings", selectmode="browse")
        self.listing.heading("name", text="Name", anchor="w")
        self.listing.heading("kind", text="Type", anchor="w")
        self.listing.column("name", width=340)
        self.listing.column("kind", width=104, stretch=False)
        self.listing.tag_configure("directory", foreground=ACCENT)
        scroll = ctk.CTkScrollbar(self.body, command=self.listing.yview, button_color=LINE)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<Double-1>", lambda e: self.open_selected() if self.listing.identify_row(e.y) else None)
        self.listing.bind("<Return>", lambda _: self.open_selected())
        self.listing.bind("<BackSpace>", lambda _: self.navigate(self.directory.parent))
        self.listing.bind("<<TreeviewSelect>>", self.selection_changed)
        self.bind("<Control-l>", lambda _: address.focus_set())
        self.open_btn = button(self.footer, "Open", self.open_selected, fg_color=ACCENT, hover_color=HOVER,
                               text_color=PAPER, state="disabled")
        self.open_btn.pack(side="right", padx=(10, 20), pady=14)
        button(self.footer, "Cancel", self.destroy).pack(side="right")
        self.info = label(self.footer, "", 13, MUTED, wraplength=400)
        self.info.pack(side="left", padx=20)
        self.navigate(current.parent if current.parent.is_dir() else app_dir(), current)

    def go(self):
        try:
            path = self.directory / Path(self.location.get().strip()).expanduser()
        except RuntimeError:
            self.info.configure(text="Enter a valid file or folder path.", text_color=RED)
            return
        if path.is_file():
            if path.suffix.lower() in self.extensions:
                self.finish(path)
            else:
                self.info.configure(text=f"Choose {FORMAT_HINT}", text_color=RED)
        else:
            self.navigate(path)

    def navigate(self, directory, current=None):
        try:
            directory = directory.resolve()
            folders, files = [], []
            for path in directory.iterdir():
                if path.name.startswith((".", "~$")):
                    continue
                if path.is_dir():
                    folders.append(path)
                elif path.suffix.lower() in self.extensions and path.is_file():
                    files.append(path)
        except (OSError, RuntimeError) as exc:
            self.info.configure(text=f"Cannot open folder: {exc}", text_color=RED)
            self.open_btn.configure(state="disabled")
            return
        self.location.set(str(directory))
        self.directory = directory
        self.listing.delete(*self.listing.get_children())
        self.paths.clear()
        self.open_btn.configure(state="disabled")
        for group in (folders, files):
            for path in sorted(group, key=lambda p: p.name.casefold()):
                kind = "Folder" if group is folders else path.suffix[1:].upper()
                item = self.listing.insert("", "end", values=(path.name, kind),
                                           tags=("directory",) if group is folders else ())
                self.paths[item] = path
                if path == current:
                    self.listing.selection_set(item)
                    self.listing.focus(item)
                    self.listing.see(item)
        self.info.configure(text=FORMAT_HINT if files else
                            "No OpenDocument, Excel or CSV files in this folder.", text_color=MUTED)

    def selection_changed(self, _):
        self.open_btn.configure(state="normal" if self.listing.selection() else "disabled")

    def open_selected(self):
        selected = self.listing.selection()
        if selected:
            path = self.paths[selected[0]]
            if path.is_dir():
                self.navigate(path)
            else:
                self.finish(path)


class VerificationDialog(Dialog):
    def __init__(self, parent, values):
        super().__init__(parent, "Verification details", "calendar")
        track, line, status, date, time, course, actual, reason, expected, kind, presence, session_id = values
        identity = f"{presence}   ·   Session {session_id}" if session_id else presence
        label(self.body, f"{identity}   ·   Details: {status}", 17, ACCENT, True).pack(anchor="w")
        label(self.body, f"Row {line}   ·   {kind}   ·   {date}   ·   {time}",
              15, ACCENT, True).pack(anchor="w")
        label(self.body, f"{track}   ·   {course}", 14, bold=True, wraplength=640).pack(anchor="w", pady=10)
        details = ctk.CTkScrollableFrame(self.body, fg_color=BG, scrollbar_button_color=LINE)
        details.pack(fill="both", expand=True)
        for heading, value in (("Expected · Schedule file", expected), ("Actual · ITI", actual),
                               ("What to check" if reason else "Result", reason or "All requested details match.")):
            tile = card(details)
            tile.pack(fill="x", pady=4)
            label(tile, heading, 14, ACCENT, True).pack(anchor="w", padx=16, pady=(10, 4))
            label(tile, value, 14, INK, wraplength=580).pack(anchor="w", padx=16, pady=(0, 12))
        button(self.footer, "Close", self.destroy, fg_color=ACCENT, text_color=PAPER,
               hover_color=HOVER).pack(side="right", padx=20, pady=14)


class InstructorReviewDialog(Dialog):
    def __init__(self, parent, path, issues, *, copy_only=False):
        super().__init__(parent, "Review instructor names", "person")
        self.selections = {}
        label(self.body, "ITI couldn’t match these names", 18, bold=True).pack(anchor="w")
        label(self.body, "These sessions weren’t saved. Choose a name only if it’s the right person.",
              14, MUTED, wraplength=650).pack(anchor="w", pady=(4, 12))
        note = ("Save the schedule rows as a new CSV. The Excel file stays unchanged." if copy_only else
                "Update only the names you select. A backup will be saved beside the original.")
        label(self.body, f"{path.name}  ·  {note}\nReview the updated preview before submitting again.",
              13, MUTED, wraplength=650).pack(side="bottom", anchor="w", pady=(12, 0))
        items = ctk.CTkScrollableFrame(self.body, fg_color=BG, corner_radius=0, scrollbar_button_color=LINE)
        items.pack(fill="both", expand=True)
        for issue in issues:
            tile = card(items)
            tile.pack(fill="x", pady=4)
            label(tile, f"Row {issue['line']}   ·   {issue['course']}", 14, ACCENT, True,
                  wraplength=580).pack(anchor="w", padx=16, pady=(14, 6))
            label(tile, "In your file:  " + issue["name"], 14, bold=True,
                  wraplength=580).pack(anchor="w", padx=16, pady=(0, 8))
            if issue["choices"]:
                choice = tk.StringVar(self, value="")
                self.selections[issue["line"], issue["name"]] = choice
                for name in ["", *issue["choices"]]:
                    ctk.CTkRadioButton(tile, text=name or "Keep as written", value=name, variable=choice,
                                       command=self._update_button, font=face(14), text_color=INK if name else MUTED,
                                       fg_color=ACCENT, hover_color=HOVER, border_color=MUTED,
                                       radiobutton_width=18, radiobutton_height=18).pack(anchor="w", padx=16, pady=4)
            else:
                label(tile, "No close match. Check the full name in ITI and edit this row manually.",
                      14, MUTED, wraplength=580).pack(anchor="w", padx=16)
            frame(tile, PAPER, height=10).pack()

        button(self.footer, "Open file to edit", lambda: self.finish("open"), width=148,
               border_width=0).pack(side="left", padx=14)
        self.save = button(self.footer, "Save CSV copy" if copy_only else "Update schedule",
                           lambda: self.finish(self._changes()), width=166, state="disabled",
                           fg_color=ACCENT, hover_color=HOVER, text_color=PAPER, text_color_disabled=TINT)
        self.save.pack(side="right", padx=(10, 20), pady=14)
        button(self.footer, "Not now", self.destroy).pack(side="right")
        self._update_button()

    def _changes(self):
        return {key: choice.get() for key, choice in self.selections.items() if choice.get()}

    def _update_button(self):
        enabled = bool(self._changes())
        self.save.configure(state="normal" if enabled else "disabled", fg_color=ACCENT if enabled else MUTED)


class InstructorConflictDialog(Dialog):
    def __init__(self, parent, row, reason):
        super().__init__(parent, "Instructor availability conflict", "clock")
        label(self.body, "This session needs your attention", 18, bold=True).pack(anchor="w")
        details = card(self.body)
        details.pack(fill="x", pady=14)
        label(details, f"Row {row['line']}   ·   {row['date']}   ·   {row['time']}   ·   {row['type']}",
              14, ACCENT, True).pack(anchor="w", padx=16, pady=(14, 6))
        label(details, f"{row['track']}   ·   {row['course']}", 14, bold=True,
              wraplength=620).pack(anchor="w", padx=16)
        label(details, "Instructors: " + row["instructors"], 14, MUTED,
              wraplength=620).pack(anchor="w", padx=16, pady=(6, 14))
        label(self.body, "Continue skips this session and processes the remaining rows.\n"
              "Cancel stops the run so you can fix the schedule. Earlier saves are kept.",
              14, MUTED).pack(side="bottom", anchor="w", pady=(10, 0))
        message = ctk.CTkTextbox(self.body, fg_color=TINT, text_color=RED, wrap="word")
        message.pack(fill="both", expand=True)
        message.insert("1.0", reason)
        message.configure(state="disabled")
        button(self.footer, "Skip and continue", lambda: self.finish(True), width=186,
               fg_color=ACCENT, hover_color=HOVER, text_color=PAPER).pack(side="right", padx=(10, 20), pady=14)
        button(self.footer, "Cancel run", lambda: self.finish(False), width=140).pack(side="right")


class DuplicateDialog(Dialog):
    def __init__(self, parent, current, incoming, *, remote=False, overlap=False):
        if overlap:
            title = "Time overlap"
            note = "These sessions share a time slot. Keep both if intentional, or select one for this preview."
        elif remote:
            title = "Session already in ITI"
            note = "Replace updates this ITI session in place. Keep leaves it unchanged."
        else:
            title = "Duplicate in schedule"
            note = "Choose one version for this schedule. The original file will not be changed."
        super().__init__(parent, title, "calendar")
        label(self.body, note, 14, MUTED).pack(anchor="w", pady=(0, 10))
        context = "   ·   ".join(str(incoming[k]) for k in ("program", "intake", "branch", "track") if incoming[k])
        label(self.body, context, 13, ACCENT, True, wraplength=650).pack(anchor="w")
        label(self.body, f"{incoming['date']}   ·   {incoming['time']}",
              14, bold=True).pack(anchor="w", pady=(5, 12))
        comparison = ctk.CTkScrollableFrame(self.body, fg_color=BG, corner_radius=0, scrollbar_button_color=LINE)
        comparison.pack(fill="both", expand=True)
        comparison.columnconfigure((0, 1), weight=1, uniform="versions")
        for i, data in enumerate((current, incoming)):
            tile = card(comparison)
            tile.grid(row=0, column=i, sticky="nsew", padx=5)
            title = "Current ITI session" if remote and i == 0 else f"File row {data['line']}"
            label(tile, title, 15, ACCENT, True).pack(anchor="w", padx=16, pady=(14, 6))
            for field, fallback in (("type", "—"), ("course", "—"), ("instructors", "Not assigned"),
                                    ("mode", "—"), ("room", "Not set" if remote and i == 0 else "Any room")):
                value = data[field] or fallback
                changed = current[field] != incoming[field]
                label(tile, f"{field.title()}: {value}", 13, ACCENT if changed else MUTED,
                      bold=changed, wraplength=265).pack(anchor="w", padx=16, pady=4)
            frame(tile, PAPER, height=8).pack(pady=(0, 3))
        button(self.footer, "Stop run" if remote else "Cancel", self.destroy,
               border_width=0).pack(side="left", padx=14)
        button(self.footer, "Replace in ITI" if remote else f"Replace with row {incoming['line']}",
               lambda: self.finish(True), width=180, fg_color=ACCENT, text_color=PAPER,
               hover_color=HOVER).pack(side="right", padx=(10, 20), pady=14)
        button(self.footer, "Keep ITI session" if remote else f"Keep row {current['line']}",
               lambda: self.finish(False), width=156, fg_color=TINT, text_color=ACCENT).pack(side="right")
        if overlap:
            button(self.footer, "Keep both", lambda: self.finish("both")).pack(side="right", padx=10)
