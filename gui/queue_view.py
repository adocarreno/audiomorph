"""File queue grid — ttk.Treeview with status colouring."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from pathlib import Path
from typing import Optional

import customtkinter as ctk

from audiomorph.engine.ffprobe import ProbeResult, ValidationResult
from audiomorph.concurrency.pool import JobStatus


# Status → display text + tag name for colouring.
_STATUS_MAP: dict[JobStatus, tuple[str, str]] = {
    JobStatus.PENDING:    ("Pending",    "pending"),
    JobStatus.CONVERTING: ("Converting…","active"),
    JobStatus.VERIFYING:  ("Verifying…", "active"),
    JobStatus.SUCCESS:    ("Done",       "success"),
    JobStatus.FAILED:     ("Failed",     "error"),
    JobStatus.CANCELLED:  ("Cancelled",  "cancelled"),
    JobStatus.SKIPPED:    ("Skipped",    "cancelled"),
}

_COLUMNS = ("#", "Filename", "Format", "Duration", "Status", "Result")
_COL_WIDTHS = (32, 280, 100, 80, 100, 260)


class QueueView(ctk.CTkFrame):
    """
    Scrollable multi-column table of queued files.
    Rows are identified by a numeric job_id (assigned at insertion time).
    """

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(parent, **kwargs)
        self._job_id_counter = 0
        self._rows: dict[int, dict] = {}     # job_id → {iid, path, probe}
        self._iid_to_id: dict[str, int] = {}  # reverse map; removal was O(n) per row
        self._seen: set[Path] = set()         # resolved paths already queued
        self._build()

    def _build(self) -> None:
        style = ttk.Style()
        # Adapt colours to the current CTk appearance.
        bg = self._get_bg()
        fg = self._get_fg()
        sel_bg = "#1f538d"

        style.theme_use("default")
        style.configure(
            "Queue.Treeview",
            background=bg,
            foreground=fg,
            fieldbackground=bg,
            rowheight=22,
            font=("", 12),
            borderwidth=0,
        )
        style.configure(
            "Queue.Treeview.Heading",
            background=bg,
            foreground=fg,
            font=("", 12, "bold"),
        )
        style.map("Queue.Treeview", background=[("selected", sel_bg)])

        frame = tk.Frame(self, bg=bg)
        frame.pack(fill="both", expand=True)

        vsb = ttk.Scrollbar(frame, orient="vertical")
        hsb = ttk.Scrollbar(frame, orient="horizontal")

        self._tree = ttk.Treeview(
            frame,
            columns=_COLUMNS,
            show="headings",
            style="Queue.Treeview",
            yscrollcommand=vsb.set,
            xscrollcommand=hsb.set,
            selectmode="extended",
        )
        vsb.configure(command=self._tree.yview)
        hsb.configure(command=self._tree.xview)

        for col, w in zip(_COLUMNS, _COL_WIDTHS):
            anchor = "center" if col in ("#", "Duration", "Status") else "w"
            self._tree.heading(col, text=col)
            self._tree.column(col, width=w, minwidth=30, anchor=anchor)

        # Row tags for status colouring.
        self._tree.tag_configure("pending",   foreground=fg)
        self._tree.tag_configure("active",    foreground="#3a9ad9")
        self._tree.tag_configure("success",   foreground="#3cb371")
        self._tree.tag_configure("error",     foreground="#e05252")
        self._tree.tag_configure("cancelled", foreground="#999999")

        self._tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

    # ── Public API ────────────────────────────────────────────────────────────

    def add_files(self, validation_results: list[ValidationResult],
                  source_root: Optional[Path] = None) -> list[int]:
        """
        Append validated files to the queue.  Only adds *valid* entries.
        Returns list of assigned job_ids.
        """
        ids: list[int] = []
        for vr in validation_results:
            if not vr.valid or vr.probe is None:
                continue
            # One resolve() per file, hashed. The old scan re-resolved every
            # queued path for every incoming one — ~1M syscalls at 1000 files.
            try:
                key = vr.path.resolve()
            except OSError:
                key = vr.path
            if key in self._seen:
                continue
            self._seen.add(key)
            job_id = self._job_id_counter
            self._job_id_counter += 1
            p = vr.probe
            dur = f"{int(p.duration_s // 60)}:{int(p.duration_s % 60):02d}" if p.duration_s else "?"
            iid = self._tree.insert(
                "", "end",
                values=(job_id + 1, vr.path.name, p.format_key, dur, "Pending", ""),
                tags=("pending",),
            )
            self._rows[job_id] = {"iid": iid, "path": vr.path, "probe": p,
                                  "key": key, "root": source_root}
            self._iid_to_id[iid] = job_id
            ids.append(job_id)
        return ids

    def remove_selected(self) -> None:
        selection = self._tree.selection()
        for iid in selection:
            job_id = self._iid_to_id.pop(iid, None)
            if job_id is not None:
                row = self._rows.pop(job_id, None)
                if row is not None:
                    self._seen.discard(row["key"])
        if selection:
            self._tree.delete(*selection)

    def clear(self) -> None:
        self._tree.delete(*self._tree.get_children())
        self._rows.clear()
        self._iid_to_id.clear()
        self._seen.clear()
        # The counter is deliberately NOT reset: results from a run still in
        # flight are addressed by job_id, and recycling ids would apply them
        # to whatever row took the number next.

    def all_job_ids(self) -> list[int]:
        return list(self._rows.keys())

    def get_path(self, job_id: int) -> Optional[Path]:
        row = self._rows.get(job_id)
        return row["path"] if row else None

    def get_probe(self, job_id: int) -> Optional[ProbeResult]:
        row = self._rows.get(job_id)
        return row["probe"] if row else None

    def get_root(self, job_id: int) -> Optional[Path]:
        row = self._rows.get(job_id)
        return row["root"] if row else None

    def set_status(self, job_id: int, status: JobStatus, result: str = "") -> None:
        row = self._rows.get(job_id)
        if row is None:
            return
        text, tag = _STATUS_MAP.get(status, ("?", "pending"))
        self._tree.item(row["iid"], values=(
            *self._tree.item(row["iid"], "values")[:4],
            text,
            result,
        ), tags=(tag,))

    def count(self) -> int:
        return len(self._rows)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get_bg(self) -> str:
        mode = ctk.get_appearance_mode()
        return "#2b2b2b" if mode == "Dark" else "#f0f0f0"

    def _get_fg(self) -> str:
        mode = ctk.get_appearance_mode()
        return "#dce4ee" if mode == "Dark" else "#1a1a1a"
